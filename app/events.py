"""In-process pub/sub. Every event is written to the `events` table and pushed to every
WebSocket subscriber."""

import asyncio
import logging

from sqlalchemy import select

from app.models import Event

log = logging.getLogger(__name__)

EVENT_KINDS = {
    "match_found",
    "negotiation_started",
    "message",
    "negotiation_ended",
    "proposal_ready",
    "meeting_booked",
    "proposal_rejected",
    "safety_block",
    "rate_limited",
    "demo_reset",
}


def event_dict(ev: Event) -> dict:
    return {
        "id": ev.id,
        "kind": ev.kind,
        "payload": ev.payload,
        "created_at": ev.created_at.isoformat() + "Z",
    }


class EventBus:
    def __init__(self, session_factory):
        self.session_factory = session_factory
        self._subscribers: set[asyncio.Queue] = set()

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)

    async def publish(self, kind: str, payload: dict) -> dict:
        if kind not in EVENT_KINDS:
            raise ValueError(f"unknown event kind {kind}")
        async with self.session_factory() as session:
            ev = Event(kind=kind, payload=payload)
            session.add(ev)
            await session.commit()
            data = event_dict(ev)
        for q in list(self._subscribers):
            try:
                q.put_nowait(data)
            except asyncio.QueueFull:
                log.warning("dropping event for slow subscriber")
        return data

    async def recent(self, limit: int = 30) -> list[dict]:
        async with self.session_factory() as session:
            rows = (await session.execute(select(Event).order_by(Event.id.desc()).limit(limit))).scalars()
            return [event_dict(e) for e in rows]
