"""Product metrics computed from the database."""

import statistics

from sqlalchemy import func, select

from app.models import LLMCall, Meeting, Negotiation


async def compute_metrics(session) -> dict:
    negs = (await session.execute(select(Negotiation))).scalars().all()
    finished = [n for n in negs if n.outcome]
    accepted = [n for n in finished if n.outcome == "accept"]
    booked = [n for n in negs if n.state == "booked"]
    meetings = {m.negotiation_id: m for m in (await session.execute(select(Meeting))).scalars().all()}

    times = [(meetings[n.id].created_at - n.started_at).total_seconds() for n in booked if n.id in meetings]
    score_calls = (
        await session.execute(
            select(
                func.count(),
                func.coalesce(func.sum(LLMCall.input_tokens + LLMCall.output_tokens), 0),
            ).where(LLMCall.purpose == "score")
        )
    ).one()
    total_tokens = (
        await session.execute(
            select(func.coalesce(func.sum(LLMCall.input_tokens + LLMCall.output_tokens), 0))
        )
    ).scalar_one()
    outcomes: dict[str, int] = {}
    for n in finished:
        outcomes[n.outcome] = outcomes.get(n.outcome, 0) + 1

    return {
        "negotiations": len(negs),
        "finished": len(finished),
        "outcomes": outcomes,
        "acceptance_rate": round(len(accepted) / len(finished), 3) if finished else None,
        "meetings_booked": len(booked),
        "avg_tokens_per_successful_match": (
            round(sum(n.tokens_used for n in booked) / len(booked), 1) if booked else None
        ),
        "avg_tokens_per_scored_pair": (round(score_calls[1] / score_calls[0], 1) if score_calls[0] else None),
        "median_seconds_to_match": round(statistics.median(times), 2) if times else None,
        "safety_blocks": outcomes.get("safety_block", 0),
        "total_llm_tokens": int(total_tokens),
    }
