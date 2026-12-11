"""Load data/founders.json into the database and compute embeddings.

python scripts/seed.py            # wipes existing data first
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import get_settings  # noqa: E402
from app.db import make_engine, make_session_factory  # noqa: E402
from app.embeddings import make_embedder  # noqa: E402
from app.seeding import seed  # noqa: E402


async def main() -> None:
    settings = get_settings()
    engine = make_engine(settings.database_url)
    sf = make_session_factory(engine)
    embedder = make_embedder(settings.embed_mode)
    async with sf() as session:
        n = await seed(session, embedder, settings.founders_path)
    await engine.dispose()
    print(f"Seeded {n} agents (embeddings: {settings.embed_mode}).")


if __name__ == "__main__":
    asyncio.run(main())
