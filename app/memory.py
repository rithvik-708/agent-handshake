"""Preference memory: simple, explainable weights learned from approve/reject decisions.

Weights live in `preferences.weights` as {"stage:seed": 1.25, "skill:payments": 0.75, ...}.
Approve nudges the other agent's stage and top skills up, reject nudges them down.
Matching multiplies a candidate's score by the average weight of its stage and top skills.
"""

STEP = 0.25
MIN_W, MAX_W = 0.5, 1.5
TOP_SKILLS = 3


def feature_keys(agent) -> list[str]:
    keys = [f"stage:{agent.stage}"]
    keys += [f"skill:{s.lower()}" for s in (agent.skills or [])[:TOP_SKILLS]]
    return keys


def updated_preferences(prefs: dict | None, other, approve: bool) -> dict:
    prefs = dict(prefs or {})
    weights = dict(prefs.get("weights") or {})
    delta = STEP if approve else -STEP
    for key in feature_keys(other):
        weights[key] = round(min(MAX_W, max(MIN_W, weights.get(key, 1.0) + delta)), 3)
    prefs["weights"] = weights
    return prefs


def preference_multiplier(prefs: dict | None, candidate) -> float:
    weights = (prefs or {}).get("weights") or {}
    keys = feature_keys(candidate)
    return round(sum(weights.get(k, 1.0) for k in keys) / len(keys), 3)


def apply_decision(approver, other, approve: bool) -> None:
    # Reassign (not mutate) so SQLAlchemy notices the JSON change.
    approver.preferences = updated_preferences(approver.preferences, other, approve)
