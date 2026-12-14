"""Settings loaded from environment variables (and an optional .env file)."""

from functools import lru_cache
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def normalize_database_url(url: str) -> str:
    """Accept the plain Postgres URLs hosts such as Render hand out.

    `postgres://` and `postgresql://` become `postgresql+asyncpg://`, and libpq's `sslmode`
    query parameter (which asyncpg rejects) becomes asyncpg's `ssl`.
    """
    parts = urlsplit(url)
    scheme = parts.scheme
    if scheme in ("postgres", "postgresql"):
        scheme = "postgresql+asyncpg"
    if scheme != "postgresql+asyncpg":
        return url
    query = []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        if key == "sslmode":
            if value in ("disable", "allow", "prefer"):
                continue  # asyncpg's default behaviour is close enough
            key = "ssl"
        query.append((key, value))
    return urlunsplit((scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # mock = deterministic offline client, nim = NVIDIA NIM (OpenAI-compatible), real = Anthropic.
    llm_mode: Literal["mock", "nim", "real"] = "mock"
    embed_mode: Literal["mock", "real"] = "mock"

    anthropic_api_key: str | None = None
    negotiation_model: str = "claude-sonnet-5-5"
    scoring_model: str = "claude-haiku-5-5"
    classifier_model: str = "claude-haiku-5-5"

    nvidia_api_key: str | None = None
    nim_base_url: str = "https://integrate.api.nvidia.com/v1"
    nim_negotiation_model: str = "nvidia/nemotron-3.5-super-vl-120b-a12b"
    nim_scoring_model: str = "nvidia/nemotron-3.5-lightning-30b-a3b"
    nim_classifier_model: str = "nvidia/nemotron-3.5-lightning-30b-a3b"
    nim_timeout_seconds: float = 60.0
    # Nemotron 3.5 models reason by default and can spend the whole max_tokens budget thinking,
    # returning empty content. Off by default: JSON replies come back in ~1 s with 0 reasoning tokens.
    nim_reasoning: bool = False

    # When set, mutating endpoints require it (X-Access-Token header or Authorization: Bearer).
    access_token: str | None = None

    database_url: str = "postgresql+asyncpg://handshake:handshake@localhost:5433/handshake"
    # Create tables on startup instead of relying on Alembic (used by tests and the demo script).
    auto_create_tables: bool = False
    # Load data/founders.json on startup if the agents table is empty.
    auto_seed: bool = False

    rate_limit_per_hour: int = 5
    max_turns: int = 6
    turn_delay_seconds: float = 0.7
    meetings_dir: str = "meetings"

    founders_path: str = "data/founders.json"

    @field_validator("database_url")
    @classmethod
    def _normalize_db(cls, v: str) -> str:
        return normalize_database_url(v)


@lru_cache
def get_settings() -> Settings:
    return Settings()
