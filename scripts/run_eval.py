"""Offline matching evaluation over data/eval_set.json.

Runs the same two stages the app uses (stage 1 vector filter + stage 2 two-sided scoring)
for every profile that appears on the left of a labelled pair, and prints:

- precision@3: of the labelled pairs that show up in a top 3, the share labelled `good`
- recall of good pairs: share of `good` pairs where B is in A's top 3
- bad pairs kept out: share of `bad` pairs where B is NOT in A's top 3
- the same two numbers counting only matches with min(a_needs_b, b_needs_a) >= 3
- average tokens per scored pair

    python scripts/run_eval.py              # uses LLM_MODE / EMBED_MODE from the env
"""

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.embeddings import join_list, make_embedder  # noqa: E402
from app.llm.client import make_llm_client  # noqa: E402
from app.matching import stage1_rank, stage2  # noqa: E402

# A top-3 slot is always filled; this threshold shows how many of them are real two-sided fits.
MIN_BASE_SCORE = 3


def build_agents(profiles, embedder):
    texts = []
    for p in profiles:
        texts += [join_list(p["offers"]), join_list(p["asks"])]
    vecs = embedder.embed(texts)
    agents = []
    for i, p in enumerate(profiles):
        agents.append(
            SimpleNamespace(
                **p,
                availability=[],
                contact_email=None,
                field_visibility={"availability": "mutual_opt_in", "contact_email": "mutual_opt_in"},
                preferences={"preferred_stages": [], "weights": {}},
                offers_vec=vecs[2 * i],
                asks_vec=vecs[2 * i + 1],
            )
        )
    return agents


async def evaluate(settings) -> dict:
    data = json.loads((ROOT / "data" / "eval_set.json").read_text(encoding="utf-8"))
    agents = build_agents(data["profiles"], make_embedder(settings.embed_mode))
    by_id = {a.id: a for a in agents}
    llm = make_llm_client(settings)
    cache: dict = {}
    usages: list = []

    labels = {(p["a"], p["b"]): p["label"] for p in data["pairs"]}
    tops: dict[str, list[str]] = {}
    strong: dict[str, list[str]] = {}
    for a_id in sorted({p["a"] for p in data["pairs"]}):
        a = by_id[a_id]
        ranked = stage1_rank(a, [x for x in agents if x.id != a_id])
        results = await stage2(a, ranked, llm, cache=cache, usages=usages)
        tops[a_id] = [r.agent["id"] for r in results]
        strong[a_id] = [r.agent["id"] for r in results if r.base_score >= MIN_BASE_SCORE]

    hits = [(a, b) for (a, b) in labels if b in tops[a]]
    strong_hits = [(a, b) for (a, b) in labels if b in strong[a]]
    good = [k for k, v in labels.items() if v == "good"]
    bad = [k for k, v in labels.items() if v == "bad"]
    tokens = [u.total for _, u in usages]
    return {
        "llm_mode": settings.llm_mode,
        "embed_mode": settings.embed_mode,
        "queries": len(tops),
        "labelled_pairs": len(labels),
        "precision_at_3": round(sum(labels[h] == "good" for h in hits) / len(hits), 3) if hits else 0.0,
        "recall_good_pairs": round(sum(b in tops[a] for a, b in good) / len(good), 3),
        "bad_pairs_kept_out": round(sum(b not in tops[a] for a, b in bad) / len(bad), 3),
        "precision_at_3_min_score_3": (
            round(sum(labels[h] == "good" for h in strong_hits) / len(strong_hits), 3) if strong_hits else 0.0
        ),
        "recall_good_pairs_min_score_3": round(sum(b in strong[a] for a, b in good) / len(good), 3),
        "scored_pairs": len(usages),
        "avg_tokens_per_scored_pair": round(sum(tokens) / len(tokens), 1) if tokens else 0.0,
    }


def main() -> None:
    result = asyncio.run(evaluate(get_settings()))
    width = max(len(k) for k in result)
    for k, v in result.items():
        print(f"{k.ljust(width)}  {v}")


if __name__ == "__main__":
    main()
