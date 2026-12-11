"""Generate data/eval_set.json: 50 synthetic profiles and 40 labelled pairs.

20 complementary pairs (A offers what B asks and vice versa) are labelled `good`.
10 decoys offer what a profile asks but want nothing it offers (one-sided) and 10 random
non-complementary pairs are labelled `bad`. Deterministic (fixed seed).
"""

import json
import random
from pathlib import Path

DOMAINS = [
    ["payments infrastructure", "card issuing"],
    ["machine learning models", "data science"],
    ["enterprise sales", "sales hiring"],
    ["hardware prototyping", "contract manufacturing"],
    ["product design", "brand identity"],
    ["startup legal", "contract negotiation"],
    ["seed fundraising", "investor intros"],
    ["growth marketing", "paid acquisition"],
    ["cloud devops", "kubernetes"],
    ["security audits", "penetration testing"],
    ["ios development", "android development"],
    ["data engineering", "analytics pipelines"],
    ["clinical trials", "hospital partnerships"],
    ["carbon accounting", "climate policy"],
    ["curriculum design", "school partnerships"],
    ["supply chain", "logistics operations"],
    ["technical recruiting", "talent network"],
    ["developer community", "open source"],
    ["video content", "creator partnerships"],
    ["financial modeling", "cfo services"],
    ["retail distribution", "store partnerships"],
    ["government contracts", "public procurement"],
    ["robotics control", "embedded firmware"],
    ["lab automation", "assay development"],
    ["search optimization", "content marketing"],
    ["insurance underwriting", "claims automation"],
    ["property management", "real estate deals"],
    ["game design", "multiplayer servers"],
    ["audio engineering", "podcast production"],
    ["localization", "translation services"],
    ["precision agriculture", "farm operations"],
    ["solar installation", "battery storage"],
    ["travel booking", "hospitality partnerships"],
    ["apparel sourcing", "fashion merchandising"],
    ["restaurant operations", "food safety"],
    ["drone regulation", "flight operations"],
    ["smart contracts", "token economics"],
    ["payroll compliance", "hr policies"],
    ["user research", "usability testing"],
    ["pricing strategy", "packaging experiments"],
]
STAGES = ["idea", "pre-seed", "seed", "series-a"]
TIMEZONES = ["America/New_York", "America/Chicago", "Europe/London", "Europe/Berlin", "America/Toronto"]


def profile(i: int, offers: list[str], asks: list[str], rng: random.Random) -> dict:
    return {
        "id": f"eval-{i:02d}",
        "owner_name": f"Eval Founder {i:02d}",
        "headline": f"Founder working on {offers[0]}",
        "stage": rng.choice(STAGES),
        "timezone": rng.choice(TIMEZONES),
        "skills": offers[:],
        "offers": offers,
        "asks": asks,
        "verified_signals": [
            {"type": "github", "url": f"https://github.com/eval-{i}", "verified": rng.random() < 0.5}
        ],
    }


def main() -> None:
    rng = random.Random(7)
    profiles, pairs = [], []
    for k in range(20):
        d_a, d_b = DOMAINS[2 * k], DOMAINS[2 * k + 1]
        p1 = profile(len(profiles), d_a, d_b, rng)
        profiles.append(p1)
        p2 = profile(len(profiles), d_b, d_a, rng)
        profiles.append(p2)
        pairs.append({"a": p1["id"], "b": p2["id"], "label": "good"})
    for k in range(10):
        target = profiles[2 * k]  # wants DOMAINS[2k+1]
        unrelated = DOMAINS[(2 * k + 7) % len(DOMAINS)]
        decoy = profile(len(profiles), DOMAINS[2 * k + 1][:1] + ["general advice"], unrelated, rng)
        profiles.append(decoy)
        pairs.append({"a": target["id"], "b": decoy["id"], "label": "bad"})
    for k in range(10):
        a = profiles[2 * k + 20]
        b = profiles[(2 * k + 7) % 40]
        pairs.append({"a": a["id"], "b": b["id"], "label": "bad"})

    out = Path(__file__).resolve().parent.parent / "data" / "eval_set.json"
    out.write_text(json.dumps({"profiles": profiles, "pairs": pairs}, indent=1), encoding="utf-8")
    print(f"wrote {len(profiles)} profiles and {len(pairs)} pairs to {out}")


if __name__ == "__main__":
    main()
