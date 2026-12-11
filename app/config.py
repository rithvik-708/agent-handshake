"""Settings loaded from environment variables (and an optional .env file)."""

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    llm_mode: Literal["mock", "real"] = "mock"
    embed_mode: Literal["mock", "real"] = "mock"

    anthropic_api_key: str | None = None
    negotiation_model: str = "claude-sonnet-5-5"
    scoring_model: str = "claude-haiku-5-5"
    classifier_model: str = "claude-haiku-5-5"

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


@lru_cache
def get_settings() -> Settings:
    return Settings()
