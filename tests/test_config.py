"""Tests de configuration pour le socle Second Brain."""

from pathlib import Path

from brain.config import BrainSettings, get_settings


def test_default_settings_paths():
    settings = BrainSettings(_env_file=None)

    assert settings.data_dir == Path("data")
    assert settings.vault_dir == Path("vault")
    assert settings.db_path == Path("data/brain.db")
    assert settings.self_dir == Path("vault/self")
    assert settings.inbox_dir == Path("vault/inbox")
    assert settings.sources_dir == Path("vault/sources")
    assert settings.boxes_dir == Path("vault/boxes")
    assert settings.concepts_dir == Path("vault/concepts")
    assert settings.events_backup_dir == Path("vault/events_backup")
    assert settings.archive_dir == Path("vault/archive")
    assert settings.working_memory_token_budget == 4000
    assert settings.daily_digest_limit == 20


def test_env_overrides(monkeypatch, tmp_path):
    custom_vault = tmp_path / "my_vault"
    custom_db = tmp_path / "custom.db"

    monkeypatch.setenv("BRAIN_VAULT_DIR", str(custom_vault))
    monkeypatch.setenv("BRAIN_DB_PATH", str(custom_db))
    monkeypatch.setenv("BRAIN_VAULT_GIT_AUTO_COMMIT", "false")

    settings = get_settings()

    assert settings.vault_dir == custom_vault
    assert settings.db_path == custom_db
    assert settings.vault_git_auto_commit is False
    assert settings.sources_dir == custom_vault / "sources"
    assert settings.sqlalchemy_url == f"sqlite:///{custom_db.as_posix()}"
