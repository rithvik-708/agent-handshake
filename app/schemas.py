"""Pydantic models shared by the API, the LLM layer and the tests."""

from typing import Literal

from pydantic import BaseModel, Field

Stage = Literal["idea", "pre-seed", "seed", "series-a"]
Visibility = Literal["public", "mutual_opt_in"]

# Fields that are never public, whatever field_visibility says.
INTERNAL_FIELDS = {"persona", "preferences", "offers_vec", "asks_vec", "field_visibility"}
CARD_FIELDS = [
    "id",
    "owner_name",
    "headline",
    "stage",
    "timezone",
    "skills",
    "offers",
    "asks",
    "availability",
    "verified_signals",
    "contact_email",
]


class VerifiedSignal(BaseModel):
    type: str
    url: str
    verified: bool = False


class AgentCard(BaseModel):
    id: str | None = None
    owner_name: str
    headline: str
    stage: Stage
    timezone: str
    skills: list[str] = []
    offers: list[str] = []
    asks: list[str] = []
    availability: list[str] = []
    verified_signals: list[VerifiedSignal] = []
    contact_email: str | None = None
    field_visibility: dict[str, Visibility] = Field(
        default_factory=lambda: {
            "contact_email": "mutual_opt_in",
            "availability": "mutual_opt_in",
            "default": "public",
        }
    )
    preferences: dict = Field(default_factory=lambda: {"preferred_stages": [], "weights": {}})
    persona: dict | None = None


def visibility_of(field_visibility: dict, field: str) -> str:
    return field_visibility.get(field, field_visibility.get("default", "public"))


def public_view(agent) -> dict:
    """Only the fields that may be shared before both humans approve.

    Works on ORM rows and on AgentCard objects. This is the only view of another agent
    that ever reaches an LLM prompt or the public API.
    """
    fv = getattr(agent, "field_visibility", None) or {}
    out: dict = {}
    for field in CARD_FIELDS:
        if field in INTERNAL_FIELDS:
            continue
        if field != "id" and visibility_of(fv, field) != "public":
            continue
        value = getattr(agent, field, None)
        if field == "verified_signals":
            value = [s if isinstance(s, dict) else s.model_dump() for s in (value or [])]
        out[field] = value
    return out


def mutual_opt_in_values(agent) -> dict[str, object]:
    """The agent's own fields that are released only after mutual approval."""
    fv = getattr(agent, "field_visibility", None) or {}
    return {
        f: getattr(agent, f, None)
        for f in CARD_FIELDS
        if f != "id" and visibility_of(fv, f) == "mutual_opt_in" and getattr(agent, f, None)
    }


class MatchResult(BaseModel):
    agent: dict
    a_needs_b: int
    b_needs_a: int
    base_score: float
    evidence_weight: float
    preference_weight: float
    score: float
    reason: str
    stage1_similarity: float


class StartNegotiation(BaseModel):
    agent_a: str
    agent_b: str


class Decision(BaseModel):
    agent_id: str
