from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    database_url: str = "postgresql+psycopg://paytrace:paytrace@127.0.0.1:55432/paytrace"
    test_database_url: str = (
        "postgresql+psycopg://paytrace:paytrace@127.0.0.1:55432/paytrace_test"
    )

    # Absolute path so the app behaves the same from any working directory.
    # Real environment variables take precedence over values in this file.
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
