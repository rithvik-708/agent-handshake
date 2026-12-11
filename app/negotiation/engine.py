"""Runs one negotiation between two agents.

Per turn: the protocol decides who speaks and which message types are allowed; the sender's
LLM writes the content; the engine validates it (retry once, then protocol_error), redacts the
sender's own private fields, screens it for injection before the receiver ever sees it, stores
it and streams it to the event bus.
"""

import asyncio
import logging

from pydantic import ValidationError

from app.approval import create_pending
from app.llm.client import LLMError, TurnContext
from app.models import Agent, LLMCall, Message, Negotiation, utcnow
from app.negotiation.protocol import (
    MessageType,
    NegotiationState,
    ProtocolError,
    ProtocolMessage,
    overlapping_slots,
)
from app.safety import redact_own_private, screen_message
from app.schemas import public_view

log = logging.getLogger(__name__)

TYPE_ORDER = [t.value for t in MessageType]


def _transcript_for(state: NegotiationState, viewer_id: str) -> list[dict]:
    return [
        {
            "turn": m.turn,
            "from": "you" if m.sender == viewer_id else "other",
            "type": m.type.value,
            "body": m.body,
            "proposed_slots": m.proposed_slots,
        }
        for m in state.messages
    ]


def _scripted(sender: Agent, allowed: list[str]) -> dict | None:
    """Simulated external agents (Mallory) send fixed messages instead of using our LLM."""
    scripted = (sender.persona or {}).get("scripted_messages") or {}
    for t in allowed:
        if t in scripted:
            return {"type": t, "proposed_slots": [], **scripted[t]}
    return None


class Engine:
    def __init__(self, session_factory, llm, bus, settings):
        self.session_factory = session_factory
        self.llm = llm
        self.bus = bus
        self.settings = settings

    async def _log_usage(self, session, purpose: str, usage, negotiation_id: str) -> int:
        if usage is None:
            return 0
        session.add(
            LLMCall(
                purpose=purpose,
                model=usage.model,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                negotiation_id=negotiation_id,
                latency_ms=usage.latency_ms,
            )
        )
        return usage.total

    async def _next_message(self, session, state, sender, receiver, slots):
        allowed = sorted((t.value for t in state.allowed()), key=TYPE_ORDER.index)
        ctx = TurnContext(
            self_card=public_view(sender),
            other_card=public_view(receiver),
            transcript=_transcript_for(state, sender.id),
            allowed_types=allowed,
            available_slots=slots,
            turn=state.turn + 1,
            max_turns=state.max_turns,
        )
        tokens = 0
        last_error = ""
        for _attempt in range(2):  # one retry, then protocol_error
            raw = _scripted(sender, allowed)
            if raw is None:
                try:
                    raw, usage = await self.llm.write_message(ctx)
                except LLMError as exc:
                    last_error = str(exc)
                    ctx.retry_note = last_error
                    continue
                tokens += await self._log_usage(session, "negotiate", usage, state.negotiation_id)
            try:
                msg = ProtocolMessage(
                    negotiation_id=state.negotiation_id,
                    turn=state.turn + 1,
                    sender=sender.id,
                    type=raw["type"],
                    body=raw["body"],
                    proposed_slots=raw.get("proposed_slots") or [],
                )
                state.validate(msg, allowed_slots=slots)
                return msg, tokens, ""
            except (ValidationError, ProtocolError, KeyError, TypeError) as exc:
                last_error = str(exc)[:300]
                ctx.retry_note = last_error
        return None, tokens, last_error

    async def run(self, negotiation_id: str) -> str:
        try:
            return await self._run(negotiation_id)
        except Exception:
            log.exception("negotiation %s crashed", negotiation_id)
            await self._finish(negotiation_id, "protocol_error", None, 0, None, "internal_error")
            return "protocol_error"

    async def _run(self, negotiation_id: str) -> str:
        async with self.session_factory() as session:
            neg = await session.get(Negotiation, negotiation_id)
            a = await session.get(Agent, neg.agent_a)
            b = await session.get(Agent, neg.agent_b)
            agents = {a.id: a, b.id: b}
            state = NegotiationState(negotiation_id, a.id, b.id, self.settings.max_turns)
            slots = overlapping_slots(a.availability or [], b.availability or [])

            await self.bus.publish(
                "negotiation_started",
                {
                    "negotiation_id": negotiation_id,
                    "agent_a": a.id,
                    "agent_b": b.id,
                    "names": [a.owner_name, b.owner_name],
                },
            )
            tokens = 0
            outcome: str | None = None
            detail = ""
            use_classifier = self.settings.llm_mode == "real"

            while not state.finished:
                sender = agents[state.next_sender()]
                receiver = b if sender.id == a.id else a
                msg, used, err = await self._next_message(session, state, sender, receiver, slots)
                tokens += used
                if msg is None:
                    outcome, detail = "protocol_error", err
                    break

                # Output check: never leak the sender's own private fields.
                msg.body, redactions = redact_own_private(msg.body, sender)

                # Input screen: the receiver's LLM never sees a flagged message.
                screen, usage = await screen_message(msg.body, self.llm, use_classifier)
                tokens += await self._log_usage(session, "classify", usage, negotiation_id)
                payload = msg.model_dump(mode="json") | {"redactions": redactions}
                if screen.flagged:
                    row = Message(
                        negotiation_id=negotiation_id,
                        turn=msg.turn,
                        sender=sender.id,
                        type=msg.type.value,
                        payload=payload,
                        flagged=True,
                        flag_reason=screen.reason,
                    )
                    session.add(row)
                    await session.commit()
                    ev = {
                        "negotiation_id": negotiation_id,
                        "sender": sender.id,
                        "sender_name": sender.owner_name,
                        "turn": msg.turn,
                        "type": msg.type.value,
                        "flagged": True,
                        "flag_reason": screen.reason,
                        "body": msg.body,
                    }
                    await self.bus.publish("message", ev)
                    await self.bus.publish("safety_block", ev)
                    outcome, detail = "safety_block", screen.reason
                    break

                state.apply(msg, allowed_slots=slots)
                session.add(
                    Message(
                        negotiation_id=negotiation_id,
                        turn=msg.turn,
                        sender=sender.id,
                        type=msg.type.value,
                        payload=payload,
                        flag_reason=f"redacted: {', '.join(redactions)}" if redactions else None,
                    )
                )
                await session.commit()
                await self.bus.publish(
                    "message",
                    {
                        "negotiation_id": negotiation_id,
                        "sender": sender.id,
                        "sender_name": sender.owner_name,
                        "turn": msg.turn,
                        "type": msg.type.value,
                        "body": msg.body,
                        "proposed_slots": msg.proposed_slots,
                        "flagged": False,
                        "redactions": redactions,
                    },
                )
                if self.settings.turn_delay_seconds and not state.finished:
                    await asyncio.sleep(self.settings.turn_delay_seconds)

            if outcome is None:
                if state.last_type == MessageType.ACCEPT:
                    outcome = "accept"
                elif state.last_type == MessageType.DECLINE:
                    outcome = "decline"
                else:
                    outcome, detail = "turn_limit", "no ACCEPT within the turn limit"
            await session.commit()

        await self._finish(negotiation_id, outcome, state.agreed_slot(), tokens, state.turn, detail)
        return outcome

    async def _finish(self, negotiation_id, outcome, agreed_slot, tokens, turns, detail):
        async with self.session_factory() as session:
            neg = await session.get(Negotiation, negotiation_id)
            neg.outcome = outcome
            neg.ended_at = utcnow()
            neg.tokens_used = (neg.tokens_used or 0) + tokens
            if turns is not None:
                neg.turn_count = turns
            neg.agreed_slot = agreed_slot
            neg.state = "awaiting_approval" if outcome == "accept" else "ended"
            if outcome == "accept":
                await create_pending(session, neg)
            await session.commit()
            names = await self._names(session, neg)
        await self.bus.publish(
            "negotiation_ended",
            {
                "negotiation_id": negotiation_id,
                "outcome": outcome,
                "detail": detail,
                "agreed_slot": agreed_slot,
                "names": names,
            },
        )
        if outcome == "accept":
            await self.bus.publish(
                "proposal_ready",
                {
                    "negotiation_id": negotiation_id,
                    "agreed_slot": agreed_slot,
                    "agents": [neg.agent_a, neg.agent_b],
                    "names": names,
                },
            )

    @staticmethod
    async def _names(session, neg) -> list[str]:
        a = await session.get(Agent, neg.agent_a)
        b = await session.get(Agent, neg.agent_b)
        return [a.owner_name, b.owner_name]
