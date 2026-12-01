"""Configuration centralisée du Second Brain Core (v1.2)."""

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# Priors initiaux de fiabilité par type de source (§5.5.A & §12 H3)
DEFAULT_SOURCE_TYPE_PRIORS: dict[str, float] = {
    "user_note": 0.95,
    "voice_transcript": 0.90,
    "book_chapter": 0.80,
    "peer_reviewed": 0.80,
    "textbook": 0.80,
    "official_doc": 0.65,
    "preprint": 0.65,
    "code_session": 0.70,
    "code_map": 0.65,
    "press": 0.50,
    "agent_report": 0.40,
    "blog": 0.30,
    "web_clip": 0.30,
}

# Paliers discrets de volatilité temporelle en jours (§5.5.B) — None = sans péremption
VOLATILITY_HORIZON_DAYS: dict[str, int | None] = {
    "ephemeral": 30,
    "fast_moving": 270,
    "slow_moving": 1460,
    "timeless": None,
}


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
        description="Répertoire de stockage des bases SQLite locales.",
    )
    vault_dir: Path = Field(
        default=Path("vault"),
        description="Répertoire racine du Vault Obsidian principal (dépôt Git séparé).",
    )
    vault_sensitive_dir: Path = Field(
        default=Path("vault-sensitive"),
        description="Répertoire isolé hors Git pour les Boxes sensibles (Option 4A).",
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
    exposure_escalation_threshold: int = Field(
        default=5,
        ge=1,
        description="Seuil d'expositions sans décision déclenchant `DIGEST_ESCALATED`.",
    )
    embedding_model: str = Field(
        default="Qwen/Qwen3-Embedding-0.6B-Q",
        description="Modèle d'embedding local multilingue FR/EN/Darija (fastembed).",
    )
    embedding_dim: int = Field(
        default=1024,
        ge=16,
        description="Dimension des vecteurs d'embedding actifs.",
    )
    llm_extract_model: str = Field(
        default="deepseek/deepseek-chat",
        description="Modèle économique LiteLLM pour l'extraction sur sources `normal`.",
    )
    llm_sensitive_model: str = Field(
        default="ollama/qwen2.5:7b",
        description="Modèle local pour le routage amont des sources/boxes `sensitive` (§2.9).",
    )
    llm_nli_model: str = Field(
        default="gemini/gemini-2.5-flash",
        description="Modèle d'une autre famille pour le juge NLI inter-familles (Jalon 3+).",
    )
    llm_sensitive_nli_model: str = Field(
        default="ollama/llama3.1:8b",
        description="Modèle local d'une autre famille pour le juge NLI sur sources/boxes sensibles (§2.9).",
    )
    fetch_allowed_domains: list[str] = Field(
        default_factory=list,
        description="Liste blanche optionnelle de domaines pour `fetch_source` (vide = tout domaine public).",
    )
    fetch_max_bytes: int = Field(
        default=5 * 1024 * 1024,
        ge=1024,
        description="Limite maximale après décompression pour `fetch_source` (5 Mo, §6.B).",
    )
    fetch_timeout_seconds: float = Field(
        default=15.0,
        ge=1.0,
        description="Délai d'attente réseau pour `fetch_source`.",
    )
    sleep_budget_usd: float = Field(
        default=0.50,
        ge=0.0,
        description="Plafond de coût USD par exécution du Sleep (§2.9).",
    )
    sleep_max_claims_per_run: int = Field(
        default=50,
        ge=1,
        description="Nombre maximal de claims extraits par exécution du Sleep.",
    )
    sleep_max_quote_retries: int = Field(
        default=2,
        ge=0,
        le=5,
        description="Nombre maximal de retries en cas d'échec de citation exacte (§6.C).",
    )
    source_type_priors: dict[str, float] = Field(
        default_factory=lambda: dict(DEFAULT_SOURCE_TYPE_PRIORS),
        description="Table de priors de fiabilité par type de source (§5.5.A).",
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
    def attachments_dir(self) -> Path:
        return self.vault_dir / "attachments"

    @property
    def sensitive_db_dir(self) -> Path:
        return self.data_dir / "sensitive_boxes"

    @property
    def sqlalchemy_url(self) -> str:
        """Construit l'URL SQLAlchemy SQLite (ou `:memory:` si configuré ainsi)."""
        if str(self.db_path) == ":memory:":
            return "sqlite:///:memory:"
        return f"sqlite:///{self.db_path.as_posix()}"


def get_settings() -> BrainSettings:
    """Retourne une instance fraîche de la configuration."""
    return BrainSettings()
