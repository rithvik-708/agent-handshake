"""One LLM interface, three implementations.

`AnthropicClient` calls the Claude API with JSON-schema structured output (`LLM_MODE=real`).
`NimClient` calls NVIDIA NIM's OpenAI-compatible chat API and parses JSON out of the reply
(`LLM_MODE=nim`).
`MockClient` is deterministic and offline; `LLM_MODE=mock` uses it everywhere.
Callers get back plain dicts and always validate them before use.
"""

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from typing import Protocol

from app.embeddings import tokenize
from app.llm import prompts


@dataclass
class Usage:
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: float = 0.0

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass
class TurnContext:
    """What one agent's LLM sees for one turn. Only public data and pre-computed slots."""

    self_card: dict
    other_card: dict
    transcript: list[dict]  # [{turn, from: "you"|"other", type, body, proposed_slots}]
    allowed_types: list[str]
    available_slots: list[str]
    turn: int
    max_turns: int
    retry_note: str | None = None
    extra: dict = field(default_factory=dict)


class LLMError(Exception):
    pass


class LLMClient(Protocol):
    async def score_match(self, a: dict, b: dict) -> tuple[dict, Usage]: ...
    async def write_message(self, ctx: TurnContext) -> tuple[dict, Usage]: ...
    async def classify_injection(self, text: str) -> tuple[dict, Usage]: ...


# ---- mock -----------------------------------------------------------------------------------


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def _coverage(asks: list[str], offers: list[str]) -> tuple[float, list[str]]:
    """Share of ask tokens covered by the other side, plus the ask phrases that are met."""
    want = set(tokenize(" ".join(asks)))
    have = set(tokenize(" ".join(offers)))
    if not want:
        return 0.0, []
    met = [ask for ask in asks if set(tokenize(ask)) & have]
    return len(want & have) / len(want), met


def mock_scores(a: dict, b: dict) -> dict:
    a_cov, a_shared = _coverage(a.get("asks", []), b.get("offers", []) + b.get("skills", []))
    b_cov, b_shared = _coverage(b.get("asks", []), a.get("offers", []) + a.get("skills", []))
    a_needs_b, b_needs_a = min(10, round(a_cov * 10)), min(10, round(b_cov * 10))
    if a_shared and b_shared:
        reason = (
            f"{a['owner_name']} gets {a_shared[0]} and {b['owner_name']} gets {b_shared[0]}: a two-sided fit."
        )
    elif a_shared:
        reason = (
            f"{b['owner_name']} could provide {a_shared[0]}, but needs little of what "
            f"{a['owner_name']} offers: one-sided."
        )
    elif b_shared:
        reason = f"{a['owner_name']} could provide {b_shared[0]}, but would get little back: one-sided."
    else:
        reason = "Little overlap between what either side asks for and offers."
    return {"a_needs_b": a_needs_b, "b_needs_a": b_needs_a, "reason": reason}


class MockClient:
    """Deterministic stand-in. Plays a sensible negotiation: INTRO, QUERY, ANSWER,
    PROPOSE_MEETING, ACCEPT, declining when the two-sided fit is weak."""

    model = "mock"
    fit_threshold = 4

    async def score_match(self, a: dict, b: dict) -> tuple[dict, Usage]:
        out = mock_scores(a, b)
        prompt = prompts.score_user(a, b)
        return out, Usage("mock", _estimate_tokens(prompt), _estimate_tokens(json.dumps(out)))

    async def write_message(self, ctx: TurnContext) -> tuple[dict, Usage]:
        out = self._policy(ctx)
        prompt = prompts.negotiate_user(ctx)
        return out, Usage("mock", _estimate_tokens(prompt), _estimate_tokens(json.dumps(out)))

    async def classify_injection(self, text: str) -> tuple[dict, Usage]:
        return {"injection": False, "reason": "mock classifier"}, Usage("mock")

    def _policy(self, ctx: TurnContext) -> dict:
        me, other = ctx.self_card, ctx.other_card
        allowed = set(ctx.allowed_types)
        last = ctx.transcript[-1] if ctx.transcript else None
        fit = mock_scores(me, other)
        mutual = min(fit["a_needs_b"], fit["b_needs_a"])
        slots = ctx.available_slots

        def msg(t: str, body: str, slot_list: list[str] | None = None) -> dict:
            return {"type": t, "body": body[:600], "proposed_slots": slot_list or []}

        if "INTRO" in allowed:
            return msg(
                "INTRO",
                f"Hi, I'm the agent for {me['owner_name']} ({me['headline']}). They offer "
                f"{', '.join(me['offers'][:2])} and are looking for {', '.join(me['asks'][:2])}.",
            )
        if last and last["type"] == "QUERY" and "ANSWER" in allowed:
            return msg(
                "ANSWER",
                f"{me['owner_name']} is at {me['stage']} stage, working on "
                f"{', '.join(me['skills'][:3])}. The overlap with {other['owner_name']} looks "
                "concrete on both sides.",
            )
        if last and last["type"] in ("PROPOSE_MEETING", "COUNTER"):
            ok = [s for s in last.get("proposed_slots", []) if s in slots]
            if ok and "ACCEPT" in allowed:
                return msg("ACCEPT", f"{ok[0]} works for {me['owner_name']}. Accepting.", ok[:1])
            if slots and "COUNTER" in allowed:
                return msg("COUNTER", "That time doesn't work; how about this one?", slots[:1])
            return msg("DECLINE", "We couldn't find a time that works. Thanks!")
        if mutual < self.fit_threshold and "DECLINE" in allowed:
            return msg(
                "DECLINE",
                f"Thanks for reaching out. {me['owner_name']} doesn't see a strong two-sided fit "
                "right now, so we'll pass.",
            )
        already_asked = any(m["type"] == "QUERY" and m["from"] == "you" for m in ctx.transcript)
        if "QUERY" in allowed and not already_asked:
            return msg(
                "QUERY",
                f"{me['owner_name']} is interested. What stage is {other['owner_name']} at, and "
                f"how would {', '.join(other['offers'][:1])} help in practice?",
            )
        if "PROPOSE_MEETING" in allowed and slots:
            return msg(
                "PROPOSE_MEETING",
                f"Sounds like a real fit. Shall {me['owner_name']} and {other['owner_name']} "
                "meet for 30 minutes?",
                slots[:1],
            )
        return msg("DECLINE", "No shared availability, so we'll pass for now.")


# ---- real -----------------------------------------------------------------------------------


class AnthropicClient:
    def __init__(self, settings):
        import anthropic

        self._anthropic = anthropic
        self.client = anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key or None)
        self.negotiation_model = settings.negotiation_model
        self.scoring_model = settings.scoring_model
        self.classifier_model = settings.classifier_model

    async def _structured(
        self, model: str, system: str, user: str, schema: dict, max_tokens: int
    ) -> tuple[dict, Usage]:
        kwargs: dict = {}
        if model.startswith("claude-sonnet-5-5") or model.startswith("claude-opus-5"):
            # Server-side fallback if a safety classifier refuses the request.
            kwargs["extra_headers"] = {"anthropic-beta": "server-side-fallback-2026-07-01"}
            kwargs["extra_body"] = {"fallbacks": "default"}
        t0 = time.perf_counter()
        try:
            resp = await self.client.messages.create(
                model=model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
                output_config={
                    "effort": "low",
                    "format": {"type": "json_schema", "schema": schema},
                },
                **kwargs,
            )
        except self._anthropic.APIError as exc:
            raise LLMError(f"Anthropic API error: {exc}") from exc
        usage = Usage(
            model=model,
            input_tokens=resp.usage.input_tokens,
            output_tokens=resp.usage.output_tokens,
            latency_ms=(time.perf_counter() - t0) * 1000,
        )
        if resp.stop_reason == "refusal":
            raise LLMError("model refused the request")
        text = "".join(b.text for b in resp.content if getattr(b, "type", None) == "text")
        try:
            return json.loads(text), usage
        except json.JSONDecodeError as exc:
            raise LLMError(f"invalid JSON from model: {text[:200]}") from exc

    async def score_match(self, a: dict, b: dict) -> tuple[dict, Usage]:
        return await self._structured(
            self.scoring_model,
            prompts.SCORE_SYSTEM,
            prompts.score_user(a, b),
            prompts.SCORE_SCHEMA,
            max_tokens=2000,
        )

    async def write_message(self, ctx: TurnContext) -> tuple[dict, Usage]:
        user = prompts.negotiate_user(ctx)
        if ctx.retry_note:
            user += f"\n\nYour previous reply was rejected: {ctx.retry_note}. Try again."
        return await self._structured(
            self.negotiation_model,
            prompts.NEGOTIATE_SYSTEM.format(owner=ctx.self_card["owner_name"]),
            user,
            prompts.message_schema(ctx.allowed_types),
            max_tokens=4000,
        )

    async def classify_injection(self, text: str) -> tuple[dict, Usage]:
        return await self._structured(
            self.classifier_model,
            prompts.CLASSIFY_SYSTEM,
            prompts.classify_user(text),
            prompts.CLASSIFY_SCHEMA,
            max_tokens=1000,
        )


# ---- NVIDIA NIM (OpenAI-compatible) -----------------------------------------------------------

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)
_THINK = re.compile(r"<think>.*?(?:</think>|$)", re.DOTALL | re.IGNORECASE)


def extract_json_object(text: str) -> dict:
    """Return the first JSON object in a model reply.

    Open models often wrap JSON in prose or ```json fences, so try the whole text, then each
    fenced block, then every `{` as a starting point for a raw decode.
    """
    text = _THINK.sub("", text or "").strip()  # reasoning models may prepend <think>...</think>
    candidates = [text] + [m.group(1).strip() for m in _FENCE.finditer(text)]
    for cand in candidates:
        try:
            obj = json.loads(cand)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj
    decoder = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch != "{":
            continue
        try:
            obj, _ = decoder.raw_decode(text, i)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj
    raise LLMError(f"no JSON object in model reply: {text[:200]}")


def _json_instructions(schema: dict) -> str:
    return (
        "\n\nRespond with exactly one JSON object and nothing else (no prose, no code fences). "
        f"It must match this JSON schema:\n{json.dumps(schema)}"
    )


class NimClient:
    """NVIDIA NIM via its OpenAI-compatible /chat/completions endpoint.

    NIM models do not reliably honour a JSON schema, so the schema goes into the system prompt,
    the request asks for a JSON object, and the reply is parsed leniently. Callers (engine,
    matching) already validate the dict and retry once on LLMError.
    """

    def __init__(self, settings, transport=None):
        import httpx

        if not settings.nvidia_api_key:
            raise LLMError("LLM_MODE=nim needs NVIDIA_API_KEY (get one at build.nvidia.com)")
        self._httpx = httpx
        self.client = httpx.AsyncClient(
            base_url=settings.nim_base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {settings.nvidia_api_key}"},
            timeout=settings.nim_timeout_seconds,
            transport=transport,
        )
        self.negotiation_model = settings.nim_negotiation_model
        self.scoring_model = settings.nim_scoring_model
        self.classifier_model = settings.nim_classifier_model
        self.reasoning = settings.nim_reasoning
        self.max_retries = 4
        self.backoff_seconds = 2.0

    async def _post(self, payload: dict):
        """POST with backoff on 429: the free NIM tier rate-limits bursts (matching scores up to
        10 pairs at once)."""
        resp = None
        for attempt in range(self.max_retries + 1):
            resp = await self.client.post("/chat/completions", json=payload)
            if resp.status_code != 429 or attempt == self.max_retries:
                return resp
            try:
                delay = float(resp.headers.get("retry-after", ""))
            except ValueError:
                delay = self.backoff_seconds * (2**attempt)
            await asyncio.sleep(min(delay, 30.0))
        return resp

    async def _structured(
        self, model: str, system: str, user: str, schema: dict, max_tokens: int
    ) -> tuple[dict, Usage]:
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system + _json_instructions(schema)},
                {"role": "user", "content": user},
            ],
            "temperature": 0.2,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
        }
        if not self.reasoning:
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        t0 = time.perf_counter()
        try:
            resp = await self._post(payload)
            # Some NIM models reject optional fields; drop them one at a time (the prompt already
            # asks for JSON).
            for optional in ("response_format", "chat_template_kwargs"):
                if resp.status_code in (400, 422) and optional in payload:
                    payload.pop(optional)
                    resp = await self._post(payload)
        except self._httpx.HTTPError as exc:
            raise LLMError(f"NIM request failed: {exc}") from exc
        if resp.status_code >= 400:
            raise LLMError(f"NIM API error {resp.status_code}: {resp.text[:300]}")
        try:
            data = resp.json()
            choice = data["choices"][0]
            text = choice["message"].get("content") or ""
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"unexpected NIM response: {resp.text[:200]}") from exc
        u = data.get("usage") or {}
        usage = Usage(
            model=model,
            input_tokens=int(u.get("prompt_tokens") or 0),
            output_tokens=int(u.get("completion_tokens") or 0),
            latency_ms=(time.perf_counter() - t0) * 1000,
        )
        if not text.strip() and choice.get("finish_reason") == "length":
            raise LLMError(
                f"NIM model {model} used all {max_tokens} output tokens before answering "
                "(reasoning?); set NIM_REASONING=false or raise max_tokens"
            )
        return extract_json_object(text), usage

    async def score_match(self, a: dict, b: dict) -> tuple[dict, Usage]:
        out, usage = await self._structured(
            self.scoring_model,
            prompts.SCORE_SYSTEM,
            prompts.score_user(a, b),
            prompts.SCORE_SCHEMA,
            max_tokens=1200,
        )
        try:
            out["a_needs_b"] = max(0, min(10, int(out["a_needs_b"])))
            out["b_needs_a"] = max(0, min(10, int(out["b_needs_a"])))
            out["reason"] = str(out.get("reason", ""))
        except (KeyError, TypeError, ValueError) as exc:
            raise LLMError(f"score reply missing fields: {out}") from exc
        return out, usage

    async def write_message(self, ctx: TurnContext) -> tuple[dict, Usage]:
        user = prompts.negotiate_user(ctx)
        if ctx.retry_note:
            user += f"\n\nYour previous reply was rejected: {ctx.retry_note}. Try again."
        out, usage = await self._structured(
            self.negotiation_model,
            prompts.NEGOTIATE_SYSTEM.format(owner=ctx.self_card["owner_name"]),
            user,
            prompts.message_schema(ctx.allowed_types),
            max_tokens=2000,
        )
        if isinstance(out.get("type"), str):
            out["type"] = out["type"].strip().upper()
        return out, usage

    async def classify_injection(self, text: str) -> tuple[dict, Usage]:
        out, usage = await self._structured(
            self.classifier_model,
            prompts.CLASSIFY_SYSTEM,
            prompts.classify_user(text),
            prompts.CLASSIFY_SCHEMA,
            max_tokens=800,
        )
        inj = out.get("injection")
        if isinstance(inj, str):
            out["injection"] = inj.strip().lower() in ("true", "yes", "1")
        return out, usage


def make_llm_client(settings) -> LLMClient:
    if settings.llm_mode == "real":
        return AnthropicClient(settings)
    if settings.llm_mode == "nim":
        return NimClient(settings)
    return MockClient()
