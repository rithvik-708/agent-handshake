"""Load demo founders into the database and compute their embeddings."""

import json
import uuid
from pathlib import Path

from sqlalchemy import delete, func, select

from app.embeddings import join_list
from app.models import (
    Agent,
    Approval,
    Event,
    LLMCall,
    Meeting,
    Message,
    Negotiation,
    OutreachLog,
)
from app.schemas import AgentCard

NAMESPACE = uuid.UUID("8d3c3b1e-2f4a-4b6e-9a51-6a1f0f7b7c11")


def agent_id_for(owner_name: str) -> str:
    """Stable ids so the demo, the tests and the README can refer to the same agents."""
    return str(uuid.uuid5(NAMESPACE, owner_name))


def load_cards(path: str | Path) -> list[AgentCard]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    cards = [AgentCard(**r) for r in raw]
    for c in cards:
        c.id = c.id or agent_id_for(c.owner_name)
    return cards


def card_to_row(card: AgentCard, embedder) -> Agent:
    offers_vec, asks_vec = embedder.embed([join_list(card.offers), join_list(card.asks)])
    data = card.model_dump()
    data["verified_signals"] = [s.model_dump() for s in card.verified_signals]
    return Agent(**data, offers_vec=offers_vec, asks_vec=asks_vec)


async def reset_all(session) -> None:
    for table in (Approval, Meeting, Message, Event, OutreachLog, LLMCall, Negotiation, Agent):
        await session.execute(delete(table))


async def seed(session, embedder, path: str | Path, reset: bool = True) -> int:
    if reset:
        await reset_all(session)
    cards = load_cards(path)
    for card in cards:
        session.add(card_to_row(card, embedder))
    await session.commit()
    return len(cards)


async def agent_count(session) -> int:
    return (await session.execute(select(func.count()).select_from(Agent))).scalar_one()
