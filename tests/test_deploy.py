"""Render-style database URLs and the optional access token."""

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, normalize_database_url
from app.main import create_app
from tests.conftest import make_settings


@pytest.mark.parametrize(
    "url, expected",
    [
        ("postgres://u:p@host:5432/db", "postgresql+asyncpg://u:p@host:5432/db"),
        ("postgresql://u:p@host/db", "postgresql+asyncpg://u:p@host/db"),
        ("postgresql://u:p@host/db?sslmode=require", "postgresql+asyncpg://u:p@host/db?ssl=require"),
        ("postgresql://u:p@host/db?sslmode=disable", "postgresql+asyncpg://u:p@host/db"),
        ("postgresql+asyncpg://u:p@localhost:5433/h", "postgresql+asyncpg://u:p@localhost:5433/h"),
        ("sqlite+aiosqlite:///./x.db", "sqlite+aiosqlite:///./x.db"),
    ],
)
def test_normalize_database_url(url, expected):
    assert normalize_database_url(url) == expected


def test_settings_normalize_on_load():
    s = Settings(_env_file=None, database_url="postgres://u:p@h/db")
    assert s.database_url == "postgresql+asyncpg://u:p@h/db"


def test_healthz(client):
    assert client.get("/healthz").json() == {"ok": True}


def test_no_token_configured_keeps_endpoints_open(client, ids):
    assert client.get("/config").json()["auth_required"] is False
    res = client.post("/negotiations", json={"agent_a": ids["priya"], "agent_b": ids["daniel"]})
    assert res.status_code == 200


@pytest.fixture
def locked(tmp_path):
    with TestClient(create_app(make_settings(tmp_path, access_token="s3cret"))) as c:
        yield c


def test_token_required_on_mutations(locked, ids):
    body = {"agent_a": ids["priya"], "agent_b": ids["daniel"]}
    assert locked.post("/negotiations", json=body).status_code == 401
    assert locked.post("/negotiations", json=body, headers={"X-Access-Token": "wrong"}).status_code == 401
    assert locked.post("/negotiations/x/approve", json={"agent_id": ids["priya"]}).status_code == 401
    assert locked.post("/negotiations/x/reject", json={"agent_id": ids["priya"]}).status_code == 401
    assert locked.post("/demo/reset").status_code == 401


def test_token_accepted_via_header_or_bearer(locked, ids):
    res = locked.post(
        "/negotiations",
        json={"agent_a": ids["priya"], "agent_b": ids["daniel"]},
        headers={"X-Access-Token": "s3cret"},
    )
    assert res.status_code == 200
    nid = res.json()["negotiation_id"]
    bearer = {"Authorization": "Bearer s3cret"}
    res = locked.post(f"/negotiations/{nid}/approve", json={"agent_id": ids["priya"]}, headers=bearer)
    assert res.status_code == 200


def test_reads_stay_open_with_token(locked):
    assert locked.get("/agents").status_code == 200
    assert locked.get("/metrics").status_code == 200
    assert locked.get("/config").json()["auth_required"] is True
