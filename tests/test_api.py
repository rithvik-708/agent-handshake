from tests.conftest import run_negotiation


def test_agents_lists_eight_public_cards(client):
    res = client.get("/agents")
    assert res.status_code == 200
    agents = res.json()
    assert len(agents) == 8
    for a in agents:
        assert "contact_email" not in a  # mutual_opt_in
        assert "availability" not in a  # mutual_opt_in
        assert "persona" not in a and "preferences" not in a
        assert {"id", "owner_name", "headline", "stage", "offers", "asks"} <= a.keys()


def test_ui_is_served(client):
    res = client.get("/")
    assert res.status_code == 200
    assert "Agent Handshake" in res.text
    assert client.get("/static/app.js").status_code == 200


def test_unknown_ids(client, ids):
    assert client.get("/agents/nope/matches").status_code == 404
    assert client.get("/negotiations/nope").status_code == 404
    res = client.post("/negotiations", json={"agent_a": ids["priya"], "agent_b": ids["priya"]})
    assert res.status_code == 400


def test_metrics_after_full_loop(client, ids):
    neg = run_negotiation(client, ids["priya"], ids["daniel"])
    for agent in (ids["priya"], ids["daniel"]):
        assert client.post(f"/negotiations/{neg['id']}/approve", json={"agent_id": agent}).is_success
    run_negotiation(client, ids["mallory"], ids["sam"])
    m = client.get("/metrics").json()
    assert m["negotiations"] == 2
    assert m["meetings_booked"] == 1
    assert m["acceptance_rate"] == 0.5
    assert m["safety_blocks"] == 1
    assert m["avg_tokens_per_successful_match"] > 0
    assert m["median_seconds_to_match"] is not None


def test_websocket_feed_streams_events(client, ids):
    with client.websocket_connect("/ws/feed") as ws:
        run_negotiation(client, ids["mei"], ids["lucas"])
        kinds = []
        while "negotiation_ended" not in kinds:
            kinds.append(ws.receive_json()["kind"])
    assert kinds[0] == "negotiation_started"
    assert kinds.count("message") >= 3
