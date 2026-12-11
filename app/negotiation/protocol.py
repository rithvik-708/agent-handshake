"""The negotiation protocol: message types, allowed transitions, turn limit.

Code, not the LLM, decides which message type may come next. The LLM only fills in the
body (and slots) of a message whose type this module has already allowed.
"""

from datetime import datetime, timedelta
from enum import StrEnum

from pydantic import BaseModel, Field, field_validator

PROTOCOL_VERSION = "0.1"
MAX_BODY_CHARS = 600
DEFAULT_MAX_TURNS = 6


class MessageType(StrEnum):
    INTRO = "INTRO"
    QUERY = "QUERY"
    ANSWER = "ANSWER"
    PROPOSE_MEETING = "PROPOSE_MEETING"
    COUNTER = "COUNTER"
    ACCEPT = "ACCEPT"
    DECLINE = "DECLINE"


M = MessageType
TRANSITIONS: dict[MessageType | None, frozenset[MessageType]] = {
    None: frozenset({M.INTRO}),
    M.INTRO: frozenset({M.QUERY, M.PROPOSE_MEETING, M.DECLINE}),
    M.QUERY: frozenset({M.ANSWER, M.DECLINE}),
    M.ANSWER: frozenset({M.QUERY, M.PROPOSE_MEETING, M.DECLINE}),
    M.PROPOSE_MEETING: frozenset({M.ACCEPT, M.COUNTER, M.DECLINE}),
    M.COUNTER: frozenset({M.ACCEPT, M.COUNTER, M.DECLINE}),
    M.ACCEPT: frozenset(),
    M.DECLINE: frozenset(),
}
TERMINAL = frozenset({M.ACCEPT, M.DECLINE})
SLOT_TYPES = frozenset({M.PROPOSE_MEETING, M.COUNTER})


class ProtocolError(Exception):
    """A message that breaks the protocol. `reason` is machine-readable."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


def allowed_next(last: MessageType | None) -> frozenset[MessageType]:
    return TRANSITIONS[last]


def expected_sender(turn: int, agent_a: str, agent_b: str) -> str:
    """Agent A opens (turn 1) and senders alternate."""
    return agent_a if turn % 2 == 1 else agent_b


class ProtocolMessage(BaseModel):
    negotiation_id: str
    turn: int = Field(ge=1)
    sender: str
    type: MessageType
    body: str = Field(max_length=MAX_BODY_CHARS)
    proposed_slots: list[str] = []
    protocol_version: str = PROTOCOL_VERSION

    @field_validator("protocol_version")
    @classmethod
    def _version(cls, v: str) -> str:
        if v != PROTOCOL_VERSION:
            raise ValueError(f"unsupported protocol_version {v}")
        return v


class NegotiationState:
    """Tracks one negotiation and rejects any message the protocol does not allow."""

    def __init__(self, negotiation_id: str, agent_a: str, agent_b: str, max_turns: int = DEFAULT_MAX_TURNS):
        self.negotiation_id = negotiation_id
        self.agent_a = agent_a
        self.agent_b = agent_b
        self.max_turns = max_turns
        self.messages: list[ProtocolMessage] = []

    @property
    def turn(self) -> int:
        return len(self.messages)

    @property
    def last_type(self) -> MessageType | None:
        return self.messages[-1].type if self.messages else None

    @property
    def finished(self) -> bool:
        return self.last_type in TERMINAL or self.turn >= self.max_turns

    def allowed(self) -> frozenset[MessageType]:
        if self.finished:
            return frozenset()
        return allowed_next(self.last_type)

    def next_sender(self) -> str:
        return expected_sender(self.turn + 1, self.agent_a, self.agent_b)

    def last_proposed_slots(self) -> list[str]:
        for msg in reversed(self.messages):
            if msg.type in SLOT_TYPES:
                return msg.proposed_slots
        return []

    def validate(self, msg: ProtocolMessage, allowed_slots: list[str] | None = None) -> None:
        if msg.negotiation_id != self.negotiation_id:
            raise ProtocolError("wrong_negotiation")
        if self.finished:
            raise ProtocolError("negotiation_finished")
        if msg.turn != self.turn + 1:
            raise ProtocolError("wrong_turn", f"expected {self.turn + 1}, got {msg.turn}")
        if msg.sender != self.next_sender():
            raise ProtocolError("wrong_sender", "senders must alternate")
        if msg.type not in self.allowed():
            raise ProtocolError(
                "disallowed_type", f"{msg.type} not allowed after {self.last_type or 'start'}"
            )
        if msg.type in SLOT_TYPES:
            if not msg.proposed_slots:
                raise ProtocolError("missing_slots", f"{msg.type} needs proposed_slots")
            if allowed_slots is not None:
                bad = [s for s in msg.proposed_slots if s not in allowed_slots]
                if bad:
                    raise ProtocolError("slot_not_available", ", ".join(bad))
        if msg.type == M.ACCEPT and msg.proposed_slots:
            offered = self.last_proposed_slots()
            if any(s not in offered for s in msg.proposed_slots):
                raise ProtocolError("accept_unknown_slot")

    def apply(self, msg: ProtocolMessage, allowed_slots: list[str] | None = None) -> None:
        self.validate(msg, allowed_slots)
        self.messages.append(msg)

    def agreed_slot(self) -> str | None:
        if self.last_type != M.ACCEPT:
            return None
        accepted = self.messages[-1].proposed_slots
        return (accepted or self.last_proposed_slots() or [None])[0]


# ---- availability ---------------------------------------------------------------------------

SLOT_MINUTES = 30
_FMT = "%Y-%m-%dT%H:%MZ"


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).replace(tzinfo=None)


def parse_interval(interval: str) -> tuple[datetime, datetime]:
    start, end = interval.split("/")
    return _parse(start), _parse(end)


def format_slot(start: datetime, end: datetime) -> str:
    return f"{start.strftime(_FMT)}/{end.strftime(_FMT)}"


def overlapping_slots(a: list[str], b: list[str], limit: int = 3) -> list[str]:
    """30-minute slots inside both availabilities. Computed by the engine so the LLM never
    sees either side's raw calendar."""
    slots: list[str] = []
    for ia in a:
        sa, ea = parse_interval(ia)
        for ib in b:
            sb, eb = parse_interval(ib)
            start, end = max(sa, sb), min(ea, eb)
            cur = start
            while cur + timedelta(minutes=SLOT_MINUTES) <= end:
                slots.append(format_slot(cur, cur + timedelta(minutes=SLOT_MINUTES)))
                cur += timedelta(minutes=SLOT_MINUTES)
    return sorted(set(slots))[:limit]
