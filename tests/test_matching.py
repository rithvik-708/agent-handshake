from types import SimpleNamespace

from app.embeddings import MockEmbedder, join_list
from app.llm.client import MockClient, Usage
from app.matching import passes_rules, stage1_rank, stage2
from app.memory import apply_decision, preference_multiplier, updated_preferences
from app.safety import evidence_weight


def top3(client, agent_id):
    res = client.get(f"/agents/{agent_id}/matches")
    assert res.status_code == 200
    return res.json()


def names(matches):
    return [m["agent"]["owner_name"] for m in matches]


def test_strong_pairs_are_in_each_others_top3(client, ids):
    assert "Daniel Okafor" in names(top3(client, ids["priya"]))
    assert "Priya Shah" in names(top3(client, ids["daniel"]))
    assert "Lucas Ferreira" in names(top3(client, ids["mei"]))
    assert "Mei Lin" in names(top3(client, ids["lucas"]))


def test_strong_pair_ranks_first(client, ids):
    assert names(top3(client, ids["priya"]))[0] == "Daniel Okafor"
    assert names(top3(client, ids["mei"]))[0] == "Lucas Ferreira"


def test_one_sided_pair_ranks_below_strong_pair(client, ids):
    # Sam wants Priya's payments expertise, Priya wants nothing Sam offers.
    sam = {m["agent"]["owner_name"]: m for m in top3(client, ids["sam"])}
    priya = {m["agent"]["owner_name"]: m for m in top3(client, ids["priya"])}
    assert sam["Priya Shah"]["a_needs_b"] > sam["Priya Shah"]["b_needs_a"]
    assert sam["Priya Shah"]["score"] < priya["Daniel Okafor"]["score"]

    # Aisha wants Lucas's sales playbook; Lucas does not need Aisha.
    aisha = {m["agent"]["owner_name"]: m for m in top3(client, ids["aisha"])}
    mei = {m["agent"]["owner_name"]: m for m in top3(client, ids["mei"])}
    assert aisha["Lucas Ferreira"]["a_needs_b"] > aisha["Lucas Ferreira"]["b_needs_a"]
    assert aisha["Lucas Ferreira"]["score"] < mei["Lucas Ferreira"]["score"]
    lucas_view = names(top3(client, ids["lucas"]))
    assert lucas_view[0] == "Mei Lin"


def test_matches_returns_at_most_three_and_logs_tokens(client, ids):
    m = top3(client, ids["priya"])
    assert 1 <= len(m) <= 3
    assert client.get("/metrics").json()["avg_tokens_per_scored_pair"] > 0


def test_only_public_fields_reach_the_llm(client, ids):
    seen = []

    class Spy(MockClient):
        async def score_match(self, a, b):
            seen.append((a, b))
            return await super().score_match(a, b)

    client.app.state.llm = Spy()
    client.app.state.score_cache.clear()
    top3(client, ids["priya"])
    assert seen
    for a, b in seen:
        for card in (a, b):
            assert "contact_email" not in card and "availability" not in card
            assert "persona" not in card and "preferences" not in card
            assert "@example.com" not in str(card)


def test_already_negotiated_agents_are_excluded(client, ids):
    client.post("/negotiations", json={"agent_a": ids["priya"], "agent_b": ids["daniel"]})
    assert "Daniel Okafor" not in names(top3(client, ids["priya"]))


def test_evidence_weight():
    assert evidence_weight([]) == 1.0
    assert evidence_weight([{"verified": True}, {"verified": False}]) == 1.1
    assert evidence_weight([{"verified": True}] * 5) == 1.3  # capped at 3


def card(
    name, stage="seed", skills=("x",), offers=("thing",), asks=("other",), tz="UTC", verified=0, preferred=()
):
    emb = MockEmbedder()
    o, a = emb.embed([join_list(list(offers)), join_list(list(asks))])
    return SimpleNamespace(
        id=name,
        owner_name=name,
        headline=name,
        stage=stage,
        timezone=tz,
        skills=list(skills),
        offers=list(offers),
        asks=list(asks),
        availability=[],
        contact_email=f"{name}@x.io",
        verified_signals=[{"type": "github", "url": "u", "verified": True}] * verified,
        field_visibility={"contact_email": "mutual_opt_in", "availability": "mutual_opt_in"},
        preferences={"preferred_stages": list(preferred), "weights": {}},
        offers_vec=o,
        asks_vec=a,
    )


def test_rule_filters():
    me = card("me", tz="America/New_York", preferred=["seed"])
    assert passes_rules(me, card("ok", tz="Europe/London"))
    assert not passes_rules(me, card("far", tz="Asia/Tokyo"))  # > 8 hours apart
    assert not passes_rules(me, card("stage", stage="series-a"))
    assert not passes_rules(me, me)


def test_stage1_ranks_by_asks_vs_offers():
    me = card("me", asks=["payments expertise"])
    good = card("good", offers=["payments expertise"])
    bad = card("bad", offers=["gardening tips"])
    ranked = stage1_rank(me, [bad, good])
    assert ranked[0][0].id == "good"


class FixedScores:
    """LLM stub returning preset two-sided scores."""

    def __init__(self, scores):
        self.scores = scores

    async def score_match(self, a, b):
        x, y = self.scores[b["owner_name"]]
        return {"a_needs_b": x, "b_needs_a": y, "reason": "fixed"}, Usage("fixed")


async def test_one_failed_llm_call_does_not_fail_matching():
    from app.llm.client import LLMError

    class Flaky(FixedScores):
        async def score_match(self, a, b):
            if b["owner_name"] == "broken":
                raise LLMError("model refused the request")
            return await super().score_match(a, b)

    usages: list = []
    out = await stage2(
        card("me"), [(card("broken"), 0.9), (card("ok"), 0.5)], Flaky({"ok": (5, 5)}), cache={}, usages=usages
    )
    assert [r.agent["owner_name"] for r in out] == ["ok", "broken"]
    assert out[1].score == 0 and len(usages) == 1


async def test_final_score_is_min_of_both_sides():
    me = card("me")
    llm = FixedScores({"one_sided": (10, 1), "mutual": (6, 6)})
    out = await stage2(me, [(card("one_sided"), 0.9), (card("mutual"), 0.5)], llm)
    assert [r.agent["owner_name"] for r in out] == ["mutual", "one_sided"]
    assert out[1].base_score == 1


async def test_reject_lowers_rank_of_similar_candidate_next_time():
    me = card("me")
    rejected = card("rejected", stage="series-a", skills=["crypto", "trading", "defi"])
    similar = card("similar", stage="series-a", skills=["crypto", "trading", "defi"])
    different = card("different", stage="seed", skills=["health", "clinics", "compliance"])
    llm = FixedScores({"similar": (8, 8), "different": (7, 7)})
    ranked = [(similar, 0.5), (different, 0.5)]

    before = await stage2(me, ranked, llm)
    assert [r.agent["owner_name"] for r in before] == ["similar", "different"]

    apply_decision(me, rejected, approve=False)  # the human rejects a crypto/series-a match

    after = await stage2(me, ranked, llm)
    assert [r.agent["owner_name"] for r in after] == ["different", "similar"]
    assert after[1].preference_weight < 1.0


def test_memory_weights_are_clamped():
    prefs = {}
    other = card("o", stage="seed", skills=["a"])
    for _ in range(10):
        prefs = updated_preferences(prefs, other, approve=True)
    assert set(prefs["weights"].values()) == {1.5}
    for _ in range(10):
        prefs = updated_preferences(prefs, other, approve=False)
    assert set(prefs["weights"].values()) == {0.5}
    assert preference_multiplier(prefs, other) == 0.5
