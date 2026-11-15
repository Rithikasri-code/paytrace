from pathlib import Path

from app.config import REPO_ROOT, Settings


def test_env_file_is_the_repo_root_dotenv():
    assert Path(Settings.model_config["env_file"]) == REPO_ROOT / ".env"


def test_environment_variables_supply_both_database_urls(monkeypatch):
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql+psycopg://env:env@db:5432/env_main"
    )
    monkeypatch.setenv(
        "TEST_DATABASE_URL", "postgresql+psycopg://env:env@db:5432/env_test"
    )

    settings = Settings()

    assert settings.database_url == "postgresql+psycopg://env:env@db:5432/env_main"
    assert (
        settings.test_database_url
        == "postgresql+psycopg://env:env@db:5432/env_test"
    )


def test_dotenv_supplies_both_database_urls(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "DATABASE_URL=postgresql+psycopg://file:file@db:5432/file_main\n"
        "TEST_DATABASE_URL=postgresql+psycopg://file:file@db:5432/file_test\n",
        encoding="utf-8",
    )

    settings = Settings(_env_file=env_file)

    assert settings.database_url == "postgresql+psycopg://file:file@db:5432/file_main"
    assert (
        settings.test_database_url
        == "postgresql+psycopg://file:file@db:5432/file_test"
    )


def test_environment_beats_dotenv(tmp_path, monkeypatch):
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql+psycopg://env:env@db:5432/env_wins"
    )
    env_file = tmp_path / ".env"
    env_file.write_text(
        "DATABASE_URL=postgresql+psycopg://file:file@db:5432/file_loses\n"
        "TEST_DATABASE_URL=postgresql+psycopg://file:file@db:5432/file_test\n",
        encoding="utf-8",
    )

    settings = Settings(_env_file=env_file)

    assert settings.database_url == "postgresql+psycopg://env:env@db:5432/env_wins"
    assert (
        settings.test_database_url
        == "postgresql+psycopg://file:file@db:5432/file_test"
    )
