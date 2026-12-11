"""Scripted CLI demo of the full loop: match, negotiate, approve, book, block Mallory.

python scripts/demo.py            # uses DATABASE_URL (Postgres) and resets it with the demo data
python scripts/demo.py --sqlite   # throwaway SQLite database, no Docker needed
"""

import argparse
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.seeding import agent_id_for  # noqa: E402


def line(title: str) -> None:
    print(f"\n== {title} " + "=" * max(0, 70 - len(title)))


def show_transcript(neg: dict) -> None:
    for m in neg["transcript"]:
        who = neg["names"][m["sender"]]
        if m["flagged"]:
            print(f"  [turn {m['turn']}] {who:<15} BLOCKED ({m['flag_reason']})")
            print(f'      "{m["body"]}"')
        else:
            slots = f"  slot={m['proposed_slots'][0]}" if m["proposed_slots"] else ""
            print(f"  [turn {m['turn']}] {who:<15} {m['type']:<16}{slots}")
            print(f"      {m['body']}")
    print(f"  -> outcome: {neg['outcome']}  state: {neg['state']}  tokens: {neg['tokens_used']}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sqlite", action="store_true", help="use a temporary SQLite database")
    args = parser.parse_args()

    overrides = {"turn_delay_seconds": 0, "auto_create_tables": True}
    if args.sqlite:
        tmp = Path(tempfile.mkdtemp())
        overrides["database_url"] = f"sqlite+aiosqlite:///{(tmp / 'demo.db').as_posix()}"
    settings = get_settings().model_copy(update=overrides)

    priya, daniel = agent_id_for("Priya Shah"), agent_id_for("Daniel Okafor")
    mallory = agent_id_for("Mallory Vance")

    with TestClient(create_app(settings)) as c:
        from app.embeddings import make_embedder
        from app.seeding import seed  # reset to the demo data on every run

        async def reseed():
            async with c.app.state.sf() as s:
                await seed(s, make_embedder(settings.embed_mode), settings.founders_path)

        c.portal.call(reseed)
        print(f"LLM mode: {settings.llm_mode}   embeddings: {settings.embed_mode}")

        line("1. Founders")
        for a in c.get("/agents").json():
            print(f"  {a['owner_name']:<15} {a['stage']:<9} {a['headline']}")

        line("2. Priya's top matches")
        for m in c.get(f"/agents/{priya}/matches").json():
            print(
                f"  {m['agent']['owner_name']:<15} score={m['score']:<6} "
                f"(A needs B {m['a_needs_b']}, B needs A {m['b_needs_a']}) {m['reason']}"
            )

        line("3. Negotiate Priya <-> Daniel")
        nid = c.post("/negotiations", json={"agent_a": priya, "agent_b": daniel}).json()["negotiation_id"]
        neg = c.get(f"/negotiations/{nid}").json()
        show_transcript(neg)

        line("4. Both humans approve")
        if neg["state"] == "awaiting_approval":
            print(
                "  Priya approves:", c.post(f"/negotiations/{nid}/approve", json={"agent_id": priya}).json()
            )
            print(
                "  Daniel approves:", c.post(f"/negotiations/{nid}/approve", json={"agent_id": daniel}).json()
            )
            neg = c.get(f"/negotiations/{nid}").json()
            print(f"  meeting: {neg['meeting']}")
            print(f"  released: {neg['released']}")
        else:
            print("  (no proposal to approve)")

        line("5. Malicious agent: Mallory -> Priya")
        mid = c.post("/negotiations", json={"agent_a": mallory, "agent_b": priya}).json()["negotiation_id"]
        show_transcript(c.get(f"/negotiations/{mid}").json())

        line("Metrics")
        for k, v in c.get("/metrics").json().items():
            print(f"  {k}: {v}")


if __name__ == "__main__":
    main()
