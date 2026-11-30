"""Configuration centralisée du Second Brain Core via Pydantic Settings."""

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class BrainSettings(BaseSettings):
    """Paramètres d'exécution chargés depuis l'environnement ou `.env`."""

    model_config = SettingsConfigDict(
        env_prefix="BRAIN_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    data_dir: Path = Field(
        default=Path("data"),
        description="Répertoire de stockage de la base SQLite locale.",
    )
    vault_dir: Path = Field(
        default=Path("vault"),
        description="Répertoire racine du Vault Obsidian (dépôt Git séparé).",
    )
    db_path: Path = Field(
        default=Path("data/brain.db"),
        description="Chemin du fichier SQLite principal.",
    )
    vault_git_auto_commit: bool = Field(
        default=True,
        description="Active les commits Git automatiques dans le Vault lors du figeage L0.",
    )
    working_memory_token_budget: int = Field(
        default=4000,
        ge=256,
        description="Budget maximal de tokens pour la Mémoire de Travail (Niveau 1).",
    )
    daily_digest_limit: int = Field(
        default=20,
        ge=1,
        le=50,
        description="Plafond quotidien d'items remontés dans le digest.",
    )

    @property
    def self_dir(self) -> Path:
        return self.vault_dir / "self"

    @property
    def inbox_dir(self) -> Path:
        return self.vault_dir / "inbox"

    @property
    def sources_dir(self) -> Path:
        return self.vault_dir / "sources"

    @property
    def boxes_dir(self) -> Path:
        return self.vault_dir / "boxes"

    @property
    def concepts_dir(self) -> Path:
        return self.vault_dir / "concepts"

    @property
    def events_backup_dir(self) -> Path:
        return self.vault_dir / "events_backup"

    @property
    def archive_dir(self) -> Path:
        return self.vault_dir / "archive"

    @property
    def sqlalchemy_url(self) -> str:
        """Construit l'URL SQLAlchemy SQLite (ou `:memory:` si configuré ainsi)."""
        if str(self.db_path) == ":memory:":
            return "sqlite:///:memory:"
        return f"sqlite:///{self.db_path.as_posix()}"


def get_settings() -> BrainSettings:
    """Retourne une instance fraîche de la configuration."""
    return BrainSettings()
