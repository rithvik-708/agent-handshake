from app.llm.client import MockClient, Usage
from tests.conftest import run_negotiation


def types(neg):
    return [m["type"] for m in neg["transcript"]]


def test_strong_pair_reaches_accept(client, ids):
    neg = run_negotiation(client, ids["priya"], ids["daniel"])
    assert neg["outcome"] == "accept"
    assert neg["state"] == "awaiting_approval"
    assert types(neg)[0] == "INTRO" and types(neg)[-1] == "ACCEPT"
    assert len(neg["transcript"]) <= 6
    assert neg["agreed_slot"] == "2026-12-15T16:00Z/2026-12-15T16:30Z"
    assert set(neg["approvals"].values()) == {"pending"}
    # senders alternate, A opens
    senders = [m["sender"] for m in neg["transcript"]]
    assert senders[0] == ids["priya"]
    assert all(x != y for x, y in zip(senders, senders[1:], strict=False))


def test_second_strong_pair_reaches_accept(client, ids):
    neg = run_negotiation(client, ids["mei"], ids["lucas"])
    assert neg["outcome"] == "accept"


def test_weak_fit_declines(client, ids):
    neg = run_negotiation(client, ids["tom"], ids["mei"])
    assert neg["outcome"] == "decline"
    assert types(neg)[-1] == "DECLINE"


def test_no_shared_availability_declines(client, ids):
    # Daniel and Mei have no overlapping time (and little fit); no slot is ever invented.
    neg = run_negotiation(client, ids["daniel"], ids["mei"])
    assert neg["outcome"] in ("decline", "turn_limit")
    assert neg["agreed_slot"] is None


class AlwaysQuery(MockClient):
    """Never proposes: keeps asking and answering until the turn limit."""

    async def write_message(self, ctx):
        allowed = ctx.allowed_types
        t = "INTRO" if "INTRO" in allowed else ("ANSWER" if "ANSWER" in allowed else "QUERY")
        return {"type": t, "body": f"{t} again", "proposed_slots": []}, Usage("stub", 10, 5)


def test_turn_limit_ends_as_decline(client, ids):
    client.app.state.engine.llm = AlwaysQuery()
    neg = run_negotiation(client, ids["priya"], ids["daniel"])
    assert neg["outcome"] == "turn_limit"
    assert len(neg["transcript"]) == 6
    assert neg["state"] == "ended"


class BadType(MockClient):
    calls = 0

    async def write_message(self, ctx):
        BadType.calls += 1
        return {"type": "ACCEPT", "body": "skip ahead", "proposed_slots": []}, Usage("stub", 1, 1)


def test_disallowed_type_retries_once_then_protocol_error(client, ids):
    BadType.calls = 0
    client.app.state.engine.llm = BadType()
    neg = run_negotiation(client, ids["priya"], ids["daniel"])
    assert neg["outcome"] == "protocol_error"
    assert BadType.calls == 2  # original + one retry
    assert neg["transcript"] == []


class FlakyOnce(MockClient):
    """Returns invalid output once, then behaves."""

    def __init__(self):
        self.failed = False

    async def write_message(self, ctx):
        if not self.failed:
            self.failed = True
            return {"type": "INTRO", "body": "x" * 900, "proposed_slots": []}, Usage("stub")
        return await super().write_message(ctx)


def test_invalid_output_is_retried(client, ids):
    client.app.state.engine.llm = FlakyOnce()
    neg = run_negotiation(client, ids["priya"], ids["daniel"])
    assert neg["outcome"] == "accept"


def test_llm_never_sees_raw_calendars_only_overlap(client, ids):
    seen = []

    class Spy(MockClient):
        async def write_message(self, ctx):
            seen.append(ctx)
            return await super().write_message(ctx)

    client.app.state.engine.llm = Spy()
    run_negotiation(client, ids["priya"], ids["daniel"])
    assert seen
    for ctx in seen:
        assert ctx.available_slots == [
            "2026-12-15T16:00Z/2026-12-15T16:30Z",
            "2026-12-15T16:30Z/2026-12-15T17:00Z",
        ]
        assert "availability" not in ctx.self_card and "availability" not in ctx.other_card


def test_tokens_are_recorded(client, ids):
    neg = run_negotiation(client, ids["priya"], ids["daniel"])
    assert neg["tokens_used"] > 0
