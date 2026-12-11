"""Two-stage matching.

Stage 1 (cheap, no LLM): rank candidates by cosine(A.asks_vec, B.offers_vec) with pgvector,
then apply rule filters. Stage 2 (LLM, only on the top 10): score both directions and keep
min(a_needs_b, b_needs_a), so a fit has to go both ways. Then weight by verified evidence and
by preferences learned from past approvals.
"""

import hashlib
import json
import logging
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import Float, bindparam, or_, select

from app.embeddings import cosine
from app.llm.client import LLMError
from app.memory import preference_multiplier
from app.models import EMBED_DIM, Agent, LLMCall, Negotiation
from app.safety import evidence_weight
from app.schemas import MatchResult, public_view

STAGE1_K = 10
TOP_N = 3
MAX_TZ_DIFF_HOURS = 8

log = logging.getLogger(__name__)


def tz_offset_hours(tz: str, at: datetime | None = None) -> float:
    at = at or datetime.now(UTC)
    off = at.astimezone(ZoneInfo(tz)).utcoffset()
    return off.total_seconds() / 3600 if off else 0.0


def passes_rules(agent, cand) -> bool:
    if cand.id == agent.id:
        return False
    preferred = (agent.preferences or {}).get("preferred_stages") or []
    if preferred and cand.stage not in preferred:
        return False
    diff = abs(tz_offset_hours(agent.timezone) - tz_offset_hours(cand.timezone))
    return diff <= MAX_TZ_DIFF_HOURS


def stage1_rank(agent, candidates, k: int = STAGE1_K) -> list[tuple[object, float]]:
    """Pure-Python stage 1, used on SQLite and by the offline eval."""
    scored = [
        (c, cosine(agent.asks_vec, c.offers_vec))
        for c in candidates
        if c.offers_vec is not None and passes_rules(agent, c)
    ]
    scored.sort(key=lambda x: (-x[1], x[0].owner_name))
    return scored[:k]


async def negotiated_with(session, agent_id: str) -> set[str]:
    rows = await session.execute(
        select(Negotiation.agent_a, Negotiation.agent_b).where(
            or_(Negotiation.agent_a == agent_id, Negotiation.agent_b == agent_id)
        )
    )
    return {x for a, b in rows for x in (a, b)} - {agent_id}


async def stage1(session, agent: Agent, k: int = STAGE1_K) -> list[tuple[Agent, float]]:
    excluded = await negotiated_with(session, agent.id) | {agent.id}
    base = select(Agent).where(Agent.id.not_in(excluded))
    if session.bind.dialect.name == "postgresql" and agent.asks_vec is not None:
        from pgvector.sqlalchemy import Vector

        query_vec = bindparam("q", agent.asks_vec, type_=Vector(EMBED_DIM))
        dist = Agent.offers_vec.op("<=>", return_type=Float)(query_vec)
        rows = (await session.execute(base.add_columns(dist).order_by(dist).limit(k * 5))).all()
        ranked = [(a, 1.0 - float(d)) for a, d in rows if passes_rules(agent, a)]
        return ranked[:k]
    candidates = (await session.execute(base)).scalars().all()
    return stage1_rank(agent, candidates, k)


def _cache_key(a: dict, b: dict) -> str:
    return hashlib.sha256(json.dumps([a, b], sort_keys=True).encode()).hexdigest()


def _clamp(v) -> int:
    try:
        return max(0, min(10, int(v)))
    except (TypeError, ValueError):
        return 0


async def stage2(
    agent,
    ranked: list[tuple[object, float]],
    llm,
    cache: dict | None = None,
    usages: list | None = None,
    top: int = TOP_N,
) -> list[MatchResult]:
    a_pub = public_view(agent)
    results: list[MatchResult] = []
    for cand, sim in ranked:
        b_pub = public_view(cand)  # only public fields ever reach the LLM
        key = _cache_key(a_pub, b_pub)
        if cache is not None and key in cache:
            raw = cache[key]
        else:
            try:
                raw, usage = await llm.score_match(a_pub, b_pub)
            except LLMError as exc:  # one failed call should not fail the whole match list
                log.warning("scoring %s -> %s failed: %s", agent.id, cand.id, exc)
                raw = {"a_needs_b": 0, "b_needs_a": 0, "reason": "Scoring unavailable for this pair."}
                usage = None
            if usage is not None:  # don't cache or log failed calls
                if cache is not None:
                    cache[key] = raw
                if usages is not None:
                    usages.append((f"{agent.id}:{cand.id}", usage))
        a_needs_b, b_needs_a = _clamp(raw.get("a_needs_b")), _clamp(raw.get("b_needs_a"))
        base = float(min(a_needs_b, b_needs_a))
        ev = evidence_weight(cand.verified_signals)
        pref = preference_multiplier(agent.preferences, cand)
        results.append(
            MatchResult(
                agent=b_pub,
                a_needs_b=a_needs_b,
                b_needs_a=b_needs_a,
                base_score=base,
                evidence_weight=ev,
                preference_weight=pref,
                score=round(base * ev * pref, 3),
                reason=str(raw.get("reason", ""))[:300],
                stage1_similarity=round(sim, 4),
            )
        )
    results.sort(key=lambda r: (-r.score, -r.stage1_similarity, r.agent["owner_name"]))
    return results[:top]


async def find_matches(session, agent: Agent, llm, cache: dict | None = None) -> list[MatchResult]:
    ranked = await stage1(session, agent)
    usages: list = []
    results = await stage2(agent, ranked, llm, cache=cache, usages=usages)
    for pair, u in usages:  # log tokens for every call
        session.add(
            LLMCall(
                purpose="score",
                model=u.model,
                input_tokens=u.input_tokens,
                output_tokens=u.output_tokens,
                pair=pair,
                latency_ms=u.latency_ms,
            )
        )
    await session.commit()
    return results
