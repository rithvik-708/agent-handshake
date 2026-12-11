from pathlib import Path

from app.models import Agent
from tests.conftest import run_negotiation


def approve(client, neg_id, agent_id):
    return client.post(f"/negotiations/{neg_id}/approve", json={"agent_id": agent_id})


def reject(client, neg_id, agent_id):
    return client.post(f"/negotiations/{neg_id}/reject", json={"agent_id": agent_id})


def ics_files(settings):
    d = Path(settings.meetings_dir)
    return list(d.glob("*.ics")) if d.exists() else []


def test_single_approval_books_nothing(client, ids, settings):
    neg = run_negotiation(client, ids["priya"], ids["daniel"])
    res = approve(client, neg["id"], ids["priya"])
    assert res.status_code == 200
    assert res.json()["waiting_for"] == [ids["daniel"]]
    after = client.get(f"/negotiations/{neg['id']}").json()
    assert after["state"] == "awaiting_approval"
    assert after["meeting"] is None
    assert after["released"] is None
    assert ics_files(settings) == []
    assert client.get("/metrics").json()["meetings_booked"] == 0


def test_two_approvals_book_a_valid_ics_and_release_fields(client, ids, settings):
    neg = run_negotiation(client, ids["priya"], ids["daniel"])
    with client.websocket_connect("/ws/feed") as ws:
        assert approve(client, neg["id"], ids["priya"]).is_success
        res = approve(client, neg["id"], ids["daniel"])
        assert res.status_code == 200
        kinds = []
        while "meeting_booked" not in kinds:
            kinds.append(ws.receive_json()["kind"])

    after = client.get(f"/negotiations/{neg['id']}").json()
    assert after["state"] == "booked"
    assert after["released"][ids["priya"]]["contact_email"] == "daniel@example.com"
    assert after["released"][ids["daniel"]]["contact_email"] == "priya@example.com"

    files = ics_files(settings)
    assert len(files) == 1 and str(files[0]) == after["meeting"]["ics_path"]
    ics = files[0].read_bytes().decode("utf-8")  # raw bytes: iCalendar requires CRLF
    assert ics.startswith("BEGIN:VCALENDAR\r\n") and ics.endswith("END:VCALENDAR\r\n")
    for line in (
        "VERSION:2.0",
        "BEGIN:VEVENT",
        "DTSTART:20261215T160000Z",
        "DTEND:20261215T163000Z",
        "mailto:priya@example.com",
        "mailto:daniel@example.com",
        "END:VEVENT",
    ):
        assert line in ics


def test_reject_emits_event_books_nothing_and_updates_memory(client, ids, settings):
    neg = run_negotiation(client, ids["priya"], ids["daniel"])
    assert approve(client, neg["id"], ids["daniel"]).is_success
    with client.websocket_connect("/ws/feed") as ws:
        res = reject(client, neg["id"], ids["priya"])
        assert res.json()["state"] == "rejected"
        kinds = []
        while "proposal_rejected" not in kinds:
            kinds.append(ws.receive_json()["kind"])
    assert ics_files(settings) == []
    assert approve(client, neg["id"], ids["priya"]).status_code == 409

    # Priya rejected Daniel (idea stage, ML skills): those weights went down.
    matches = client.get(f"/agents/{ids['priya']}/matches").json()
    assert all(m["agent"]["owner_name"] != "Daniel Okafor" for m in matches)


def test_reject_lowers_preference_weight_via_api(client, ids):
    neg = run_negotiation(client, ids["mei"], ids["lucas"])
    reject(client, neg["id"], ids["mei"])

    async def prefs():
        async with client.app.state.sf() as s:
            return (await s.get(Agent, ids["mei"])).preferences["weights"]

    weights = client.portal.call(prefs)  # run on the app's event loop
    assert weights["stage:series-a"] == 0.75
    assert weights["skill:enterprise sales"] == 0.75


def test_approval_rules(client, ids):
    neg = run_negotiation(client, ids["priya"], ids["daniel"])
    assert approve(client, neg["id"], ids["mei"]).status_code == 403
    assert approve(client, "missing", ids["priya"]).status_code == 404
    assert approve(client, neg["id"], ids["priya"]).is_success
    assert approve(client, neg["id"], ids["priya"]).status_code == 409  # no double vote
    blocked = run_negotiation(client, ids["mallory"], ids["sam"])
    assert approve(client, blocked["id"], ids["sam"]).status_code == 409
