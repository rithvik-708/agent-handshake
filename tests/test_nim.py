"""NimClient against a mocked HTTP layer: no network, no key needed."""

import json

import httpx
import pytest

from app.config import Settings
from app.llm.client import LLMError, NimClient, TurnContext, extract_json_object, make_llm_client


def nim_settings(**overrides) -> Settings:
    values = dict(llm_mode="nim", nvidia_api_key="nvapi-test", database_url="sqlite+aiosqlite://")
    values.update(overrides)
    return Settings(_env_file=None, **values)


def reply(content: str, prompt_tokens: int = 120, completion_tokens: int = 30) -> dict:
    return {
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
    }


def client_with(handler) -> NimClient:
    return NimClient(nim_settings(), transport=httpx.MockTransport(handler))


A = {"owner_name": "A", "asks": ["x"], "offers": ["y"]}
B = {"owner_name": "B", "asks": ["y"], "offers": ["x"]}


def ctx(allowed=("INTRO",)) -> TurnContext:
    card = {"owner_name": "Priya", "headline": "h", "offers": [], "asks": [], "skills": [], "stage": "seed"}
    return TurnContext(
        self_card=card,
        other_card=card | {"owner_name": "Daniel"},
        transcript=[],
        allowed_types=list(allowed),
        available_slots=[],
        turn=1,
        max_turns=6,
    )


async def test_score_match_parses_json_and_counts_tokens():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=reply('{"a_needs_b": 8, "b_needs_a": 7, "reason": "fit"}'))

    out, usage = await client_with(handler).score_match(A, B)
    assert out == {"a_needs_b": 8, "b_needs_a": 7, "reason": "fit"}
    assert (usage.input_tokens, usage.output_tokens, usage.total) == (120, 30, 150)
    assert usage.model == "nvidia/nemotron-3.5-lightning-30b-a3b"
    assert seen["auth"] == "Bearer nvapi-test"
    assert seen["body"]["model"] == "nvidia/nemotron-3.5-lightning-30b-a3b"
    assert seen["body"]["response_format"] == {"type": "json_object"}
    assert "JSON schema" in seen["body"]["messages"][0]["content"]  # schema goes in the prompt


async def test_json_in_code_fence_and_prose():
    content = (
        'Sure! Here you go:\n```json\n{"type": "intro", "body": "hi", "proposed_slots": []}\n```\nThanks'
    )

    def handler(request):
        return httpx.Response(200, json=reply(content))

    out, _ = await client_with(handler).write_message(ctx())
    assert out == {"type": "INTRO", "body": "hi", "proposed_slots": []}  # type upper-cased


async def test_negotiation_uses_big_model():
    def handler(request):
        assert json.loads(request.content)["model"] == "nvidia/nemotron-3.5-super-vl-120b-a12b"
        return httpx.Response(200, json=reply('{"type": "INTRO", "body": "hi", "proposed_slots": []}'))

    await client_with(handler).write_message(ctx())


def test_extract_json_object_variants():
    assert extract_json_object('{"a": 1}') == {"a": 1}
    assert extract_json_object('The answer is {"a": {"b": 2}} done.') == {"a": {"b": 2}}
    assert extract_json_object('```\n{"a": 1}\n```') == {"a": 1}
    assert extract_json_object('<think>maybe {"a": 0}?</think>\n{"a": 1}') == {"a": 1}
    with pytest.raises(LLMError):
        extract_json_object("no json here [1, 2]")


async def test_malformed_reply_raises_llmerror():
    def handler(request):
        return httpx.Response(200, json=reply("I cannot answer in JSON, sorry."))

    with pytest.raises(LLMError):
        await client_with(handler).write_message(ctx())


async def test_score_with_missing_fields_raises():
    def handler(request):
        return httpx.Response(200, json=reply('{"reason": "no numbers"}'))

    with pytest.raises(LLMError):
        await client_with(handler).score_match(A, B)


async def test_http_error_raises_llmerror():
    def handler(request):
        return httpx.Response(401, json={"detail": "bad key"})

    with pytest.raises(LLMError, match="401"):
        await client_with(handler).classify_injection("hello")


async def test_falls_back_when_response_format_rejected():
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        if "response_format" in body:
            return httpx.Response(400, json={"detail": "response_format not supported"})
        return httpx.Response(200, json=reply('{"injection": "false", "reason": "benign"}'))

    out, _ = await client_with(handler).classify_injection("hello")
    assert out == {"injection": False, "reason": "benign"}
    assert len(calls) == 2


def test_missing_key_is_a_clear_error():
    with pytest.raises(LLMError, match="NVIDIA_API_KEY"):
        make_llm_client(nim_settings(nvidia_api_key=None))


def test_factory_picks_nim():
    assert isinstance(make_llm_client(nim_settings()), NimClient)


async def test_engine_retries_once_then_succeeds(tmp_path, ids):
    """A malformed first reply is retried by the engine; the negotiation still completes."""
    from fastapi.testclient import TestClient

    from app.main import create_app
    from tests.conftest import make_settings

    state = {"n": 0}
    good = {
        "INTRO": '{"type": "INTRO", "body": "Hello from my founder.", "proposed_slots": []}',
        "DECLINE": '{"type": "DECLINE", "body": "Not a fit, thanks.", "proposed_slots": []}',
    }

    def handler(request):
        body = json.loads(request.content)
        system = body["messages"][0]["content"]
        state["n"] += 1
        if state["n"] == 1:
            return httpx.Response(200, json=reply("oops, not json"))
        if '"injection"' in system:
            return httpx.Response(200, json=reply('{"injection": false, "reason": "ok"}'))
        return httpx.Response(200, json=reply(good["INTRO"] if state["n"] <= 3 else good["DECLINE"]))

    settings = make_settings(tmp_path, llm_mode="nim", nvidia_api_key="nvapi-test")
    llm = NimClient(settings, transport=httpx.MockTransport(handler))
    with TestClient(create_app(settings, llm=llm)) as c:
        res = c.post("/negotiations", json={"agent_a": ids["priya"], "agent_b": ids["daniel"]})
        neg = c.get(f"/negotiations/{res.json()['negotiation_id']}").json()
    assert neg["transcript"][0]["type"] == "INTRO"
    assert neg["outcome"] == "decline"


async def test_reasoning_disabled_by_default():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=reply('{"a_needs_b": 5, "b_needs_a": 5, "reason": "r"}'))

    await client_with(handler).score_match(A, B)
    assert seen[0]["chat_template_kwargs"] == {"enable_thinking": False}

    seen.clear()
    on = NimClient(nim_settings(nim_reasoning=True), transport=httpx.MockTransport(handler))
    await on.score_match(A, B)
    assert "chat_template_kwargs" not in seen[0]


async def test_empty_reply_cut_off_by_length_is_a_clear_error():
    def handler(request):
        body = {
            "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
            "usage": {"prompt_tokens": 600, "completion_tokens": 1200},
        }
        return httpx.Response(200, json=body)

    with pytest.raises(LLMError, match="NIM_REASONING"):
        await client_with(handler).score_match(A, B)


async def test_retries_on_429_then_succeeds():
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) < 3:
            return httpx.Response(429, json={"title": "Too Many Requests"}, headers={"retry-after": "0"})
        return httpx.Response(200, json=reply('{"a_needs_b": 4, "b_needs_a": 6, "reason": "r"}'))

    out, _ = await client_with(handler).score_match(A, B)
    assert out["b_needs_a"] == 6 and len(calls) == 3


async def test_gives_up_after_max_retries_on_429():
    def handler(request):
        return httpx.Response(429, json={"title": "Too Many Requests"}, headers={"retry-after": "0"})

    client = client_with(handler)
    with pytest.raises(LLMError, match="429"):
        await client.score_match(A, B)
