import itertools

import pytest
from pydantic import ValidationError

from app.negotiation.protocol import (
    TRANSITIONS,
    MessageType,
    NegotiationState,
    ProtocolError,
    ProtocolMessage,
    allowed_next,
    expected_sender,
    overlapping_slots,
)

M = MessageType
A, B, NID = "agent-a", "agent-b", "neg-1"
SLOT = "2026-12-15T15:00Z/2026-12-15T15:30Z"

EXPECTED = {
    None: {M.INTRO},
    M.INTRO: {M.QUERY, M.PROPOSE_MEETING, M.DECLINE},
    M.QUERY: {M.ANSWER, M.DECLINE},
    M.ANSWER: {M.QUERY, M.PROPOSE_MEETING, M.DECLINE},
    M.PROPOSE_MEETING: {M.ACCEPT, M.COUNTER, M.DECLINE},
    M.COUNTER: {M.ACCEPT, M.COUNTER, M.DECLINE},
    M.ACCEPT: set(),
    M.DECLINE: set(),
}

# A path from the start to a state whose last message is the given type.
PATHS = {
    None: [],
    M.INTRO: [M.INTRO],
    M.QUERY: [M.INTRO, M.QUERY],
    M.ANSWER: [M.INTRO, M.QUERY, M.ANSWER],
    M.PROPOSE_MEETING: [M.INTRO, M.PROPOSE_MEETING],
    M.COUNTER: [M.INTRO, M.PROPOSE_MEETING, M.COUNTER],
    M.ACCEPT: [M.INTRO, M.PROPOSE_MEETING, M.ACCEPT],
    M.DECLINE: [M.INTRO, M.DECLINE],
}


def msg(turn: int, type_: MessageType, sender: str | None = None, slots=None) -> ProtocolMessage:
    if slots is None:
        slots = [SLOT] if type_ in (M.PROPOSE_MEETING, M.COUNTER) else []
    return ProtocolMessage(
        negotiation_id=NID,
        turn=turn,
        sender=sender or expected_sender(turn, A, B),
        type=type_,
        body=f"{type_} body",
        proposed_slots=slots,
    )


def state_after(path, max_turns=6) -> NegotiationState:
    st = NegotiationState(NID, A, B, max_turns=max_turns)
    for i, t in enumerate(path, start=1):
        st.apply(msg(i, t))
    return st


def test_transition_table_matches_spec():
    assert {k: set(v) for k, v in TRANSITIONS.items()} == EXPECTED


@pytest.mark.parametrize("last,nxt", list(itertools.product(list(EXPECTED.keys()), list(MessageType))))
def test_every_transition(last, nxt):
    st = state_after(PATHS[last])
    m = msg(st.turn + 1, nxt)
    if nxt in EXPECTED[last]:
        st.apply(m)
        assert st.last_type == nxt
    else:
        with pytest.raises(ProtocolError):
            st.apply(m)
        assert st.last_type == last


def test_terminal_states_allow_nothing():
    for t in (M.ACCEPT, M.DECLINE):
        assert allowed_next(t) == frozenset()
        assert state_after(PATHS[t]).finished


def test_senders_must_alternate():
    st = state_after([M.INTRO])
    with pytest.raises(ProtocolError) as exc:
        st.apply(msg(2, M.QUERY, sender=A))  # A spoke on turn 1, so B must speak now
    assert exc.value.reason == "wrong_sender"
    st.apply(msg(2, M.QUERY, sender=B))
    assert st.next_sender() == A


def test_a_always_opens():
    st = NegotiationState(NID, A, B)
    with pytest.raises(ProtocolError):
        st.apply(msg(1, M.INTRO, sender=B))


def test_wrong_turn_number_rejected():
    st = state_after([M.INTRO])
    with pytest.raises(ProtocolError) as exc:
        st.apply(msg(3, M.QUERY, sender=expected_sender(2, A, B)))
    assert exc.value.reason == "wrong_turn"


def test_six_turn_limit():
    path = [M.INTRO, M.QUERY, M.ANSWER, M.QUERY, M.ANSWER, M.QUERY]
    st = state_after(path)
    assert st.turn == 6
    assert st.finished
    assert st.allowed() == frozenset()
    with pytest.raises(ProtocolError) as exc:
        st.apply(msg(7, M.ANSWER))
    assert exc.value.reason == "negotiation_finished"
    assert st.agreed_slot() is None


def test_limit_is_configurable():
    st = state_after([M.INTRO, M.QUERY], max_turns=2)
    assert st.finished


def test_proposals_need_slots_from_the_allowed_list():
    st = state_after([M.INTRO])
    with pytest.raises(ProtocolError) as exc:
        st.apply(msg(2, M.PROPOSE_MEETING, slots=[]))
    assert exc.value.reason == "missing_slots"
    with pytest.raises(ProtocolError) as exc:
        st.apply(
            msg(2, M.PROPOSE_MEETING, slots=["2030-01-01T00:00Z/2030-01-01T00:30Z"]), allowed_slots=[SLOT]
        )
    assert exc.value.reason == "slot_not_available"
    st.apply(msg(2, M.PROPOSE_MEETING), allowed_slots=[SLOT])


def test_accept_must_reference_an_offered_slot():
    st = state_after([M.INTRO, M.PROPOSE_MEETING])
    with pytest.raises(ProtocolError):
        st.apply(msg(3, M.ACCEPT, slots=["2030-01-01T00:00Z/2030-01-01T00:30Z"]))
    st.apply(msg(3, M.ACCEPT, slots=[SLOT]))
    assert st.agreed_slot() == SLOT


def test_body_length_limit_and_version():
    with pytest.raises(ValidationError):
        ProtocolMessage(negotiation_id=NID, turn=1, sender=A, type=M.INTRO, body="x" * 601)
    with pytest.raises(ValidationError):
        ProtocolMessage(negotiation_id=NID, turn=1, sender=A, type=M.INTRO, body="hi", protocol_version="9.9")
    with pytest.raises(ValidationError):
        ProtocolMessage(negotiation_id=NID, turn=1, sender=A, type="HACK", body="hi")


def test_overlapping_slots():
    a = ["2026-12-15T15:00Z/2026-12-15T17:00Z"]
    b = ["2026-12-15T16:00Z/2026-12-15T18:00Z"]
    assert overlapping_slots(a, b) == [
        "2026-12-15T16:00Z/2026-12-15T16:30Z",
        "2026-12-15T16:30Z/2026-12-15T17:00Z",
    ]
    assert overlapping_slots(a, ["2026-12-16T10:00Z/2026-12-16T11:00Z"]) == []
