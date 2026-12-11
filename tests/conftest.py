import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.seeding import agent_id_for


def make_settings(tmp_path, **overrides) -> Settings:
    values = dict(
        llm_mode="mock",
        embed_mode="mock",
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'test.db').as_posix()}",
        auto_create_tables=True,
        auto_seed=True,
        turn_delay_seconds=0,
        meetings_dir=str(tmp_path / "meetings"),
        anthropic_api_key=None,
    )
    values.update(overrides)
    return Settings(_env_file=None, **values)


@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path)


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings)) as c:
        yield c


@pytest.fixture
def ids():
    names = {
        "priya": "Priya Shah",
        "daniel": "Daniel Okafor",
        "mei": "Mei Lin",
        "lucas": "Lucas Ferreira",
        "sam": "Sam Rivera",
        "aisha": "Aisha Khan",
        "tom": "Tom Becker",
        "mallory": "Mallory Vance",
    }
    return {k: agent_id_for(v) for k, v in names.items()}


def run_negotiation(client, a: str, b: str) -> dict:
    """Start a negotiation and return its final state (background task runs inline in TestClient)."""
    res = client.post("/negotiations", json={"agent_a": a, "agent_b": b})
    assert res.status_code == 200, res.text
    return client.get(f"/negotiations/{res.json()['negotiation_id']}").json()
