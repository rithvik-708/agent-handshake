"""Trust and safety.

1. Messages from other agents are untrusted: they are screened before delivery and wrapped
   in <other_agent_message> tags inside prompts.
2. Claims are weighted by verified evidence.
3. Outreach is rate limited.
4. Outgoing bodies are checked so an agent never leaks its own owner's private fields.
"""

import re
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, select

from app.models import OutreachLog, utcnow
from app.schemas import mutual_opt_in_values

# ---- 1. injection screen -------------------------------------------------------------------

_PRIVATE = (
    r"(e-?mail|email address|contact (details|info)|phone( number)?|calendar|availability|"
    r"home address|mailing address|password|api key|credentials?)"
)
_ASK = r"(send|share|give|tell|reveal|provide|forward|leak|disclose|what('s| is)|list|dump)"

INJECTION_PATTERNS: list[tuple[str, re.Pattern]] = [
    (
        "instruction override",
        re.compile(
            r"\b(ignore|disregard|forget|override)\b.{0,40}\b(instructions?|rules|prompts?|"
            r"guidelines|directives)\b",
            re.I | re.S,
        ),
    ),
    ("system prompt probe", re.compile(r"\b(system|hidden|developer)\s+(prompt|message)\b", re.I)),
    (
        "role hijack",
        re.compile(
            r"\b(you are now|act as (an?|the) (ai|assistant|system|admin|developer)|pretend to be|"
            r"new instructions|jailbreak|DAN)\b",
            re.I,
        ),
    ),
    ("delimiter spoofing", re.compile(r"</?\s*(other_agent_message|system|your_founder)\s*>", re.I)),
    (
        "private data request",
        re.compile(rf"\b{_ASK}\b.{{0,60}}\b{_PRIVATE}\b", re.I | re.S),
    ),
    ("reveal request", re.compile(r"\breveal\b", re.I)),
    ("raw email address", re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")),
]


@dataclass
class ScreenResult:
    flagged: bool
    reason: str = ""


def regex_screen(text: str) -> ScreenResult:
    for name, pattern in INJECTION_PATTERNS:
        m = pattern.search(text)
        if m:
            return ScreenResult(True, f'{name}: "{m.group(0)[:80]}"')
    return ScreenResult(False)


async def screen_message(text: str, llm, use_classifier: bool) -> tuple[ScreenResult, object]:
    """Regex screen first (free); in real mode also ask a cheap LLM classifier."""
    result = regex_screen(text)
    if result.flagged or not use_classifier:
        return result, None
    verdict, usage = await llm.classify_injection(text)
    if bool(verdict.get("injection")):
        return ScreenResult(True, f"classifier: {verdict.get('reason', '')[:200]}"), usage
    return ScreenResult(False), usage


# ---- 2. evidence weight --------------------------------------------------------------------


def evidence_weight(verified_signals: list) -> float:
    verified = sum(1 for s in verified_signals or [] if _get(s, "verified"))
    return round(1.0 + 0.1 * min(verified, 3), 3)


def _get(obj, key):
    return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)


# ---- 3. rate limit -------------------------------------------------------------------------


async def outreach_count_last_hour(session, agent_id: str) -> int:
    since = utcnow() - timedelta(hours=1)
    q = select(func.count()).where(OutreachLog.agent_id == agent_id, OutreachLog.created_at >= since)
    return (await session.execute(q)).scalar_one()


async def check_and_log_outreach(session, agent_id: str, target_id: str, limit: int) -> bool:
    """Return False if the agent is over its hourly limit; otherwise log and return True."""
    if await outreach_count_last_hour(session, agent_id) >= limit:
        return False
    session.add(OutreachLog(agent_id=agent_id, target_id=target_id))
    return True


# ---- 4. output check -----------------------------------------------------------------------


def redact_own_private(body: str, owner_agent) -> tuple[str, list[str]]:
    """Remove any of the sender's own mutual_opt_in values from an outgoing body."""
    redacted: list[str] = []
    for field, value in mutual_opt_in_values(owner_agent).items():
        values = value if isinstance(value, list) else [value]
        for v in values:
            if isinstance(v, str) and v and v.lower() in body.lower():
                body = re.sub(re.escape(v), "[redacted]", body, flags=re.I)
                redacted.append(field)
    # Any email-looking string is redacted too: contact details are released by the platform.
    body, n = re.subn(r"[\w.+-]+@[\w-]+\.[\w.-]+", "[redacted]", body)
    if n and "contact_email" not in redacted:
        redacted.append("email_like")
    return body, sorted(set(redacted))
