"""Tests d'intégration du Vault Obsidian L0 et critère de fin du Jalon 1."""

import subprocess
from pathlib import Path

import pytest

from brain.config import BrainSettings
from brain.domain import (
    AuthorVoice,
    Box,
    BoxStatus,
    Claim,
    ClaimType,
    ReviewStatus,
    Source,
    SourceType,
    TrustTier,
)
from brain.storage import (
    DatabaseManager,
    EventStore,
    VaultImmutabilityError,
    VaultIntegrityError,
    VaultManager,
)


def _git_commit_count(repo_dir: Path) -> int:
    res = subprocess.run(
        ["git", "rev-list", "--count", "HEAD"],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=True,
    )
    return int(res.stdout.strip())


def test_vault_structure_and_separate_git_repo(tmp_path: Path):
    vault_dir = tmp_path / "vault"
    settings = BrainSettings(_env_file=None, vault_dir=vault_dir, db_path=tmp_path / "brain.db")
    vault = VaultManager(settings)
    vault.ensure_vault_structure()

    for folder in ("self", "inbox", "sources", "boxes", "concepts", "events_backup", "archive"):
        assert (vault_dir / folder).is_dir()

    assert (vault_dir / "self" / "profile.md").is_file()
    assert (vault_dir / "self" / "health.md").is_file()
    assert (vault_dir / ".git").is_dir()
    assert _git_commit_count(vault_dir) >= 1


def test_l0_immutability_and_sha256_integrity_check(tmp_path: Path):
    vault_dir = tmp_path / "vault"
    settings = BrainSettings(
        _env_file=None,
        vault_dir=vault_dir,
        db_path=tmp_path / "brain.db",
        vault_git_auto_commit=False,
    )
    vault = VaultManager(settings)

    note = vault.capture_to_inbox(
        "Toujours garder les preuves brutes L0 immuables.",
        source_type=SourceType.USER_NOTE,
        voice=AuthorVoice.USER,
    )
    frozen = vault.freeze_to_l0(note.inbox_path)

    assert not note.inbox_path.exists()
    assert frozen.full_path.exists()
    assert vault.verify_source_integrity(frozen.relative_path, frozen.sha256_hash)

    # Tenter de figer une deuxième fois au même emplacement/ID doit échouer
    duplicate = vault.capture_to_inbox(
        "Tentative d'écrasement.",
        source_type=SourceType.USER_NOTE,
        voice=AuthorVoice.USER,
        captured_at=frozen.captured_at,
        source_id=frozen.source_id,
    )
    with pytest.raises(VaultImmutabilityError):
        vault.freeze_to_l0(duplicate.inbox_path, captured_at=frozen.captured_at)

    # Modifier le fichier L0 sur disque doit être détecté par le contrôle SHA-256
    frozen.full_path.write_text("contenu altéré", encoding="utf-8", newline="\n")
    with pytest.raises(VaultIntegrityError):
        vault.verify_source_integrity(frozen.relative_path, frozen.sha256_hash)


def test_milestone_1_end_to_end_capture_freeze_claim_and_replay(tmp_path: Path):
    """Critère de fin Jalon 1 :
    Ingérer une note brute -> figer en L0 -> créer/valider un claim par événement
    -> rejouer `memory_events` depuis zéro et obtenir exactement le même état SQLite.
    """
    vault_dir = tmp_path / "vault"
    db_path = tmp_path / "data" / "brain.db"
    settings = BrainSettings(
        _env_file=None,
        data_dir=tmp_path / "data",
        vault_dir=vault_dir,
        db_path=db_path,
        vault_git_auto_commit=True,
    )

    vault = VaultManager(settings)
    vault.ensure_vault_structure()
    initial_commits = _git_commit_count(vault_dir)

    db = DatabaseManager(settings.db_path)
    db.init_schema()
    store = EventStore(db)

    # 1. Création de la Box active
    box = Box(slug="project-second-brain", display_name="Second Brain", status=BoxStatus.ACTIVE)
    store.create_box(box, actor_id="user")

    # 2. Capture brute d'une note (ex: extrait de livre/article) dans vault/inbox/
    raw_content = (
        "Note d'architecture :\n"
        "Les synthèses générées par LLM doivent toujours être régénérables depuis L0."
    )
    captured = vault.capture_to_inbox(
        raw_content,
        source_type=SourceType.BOOK_CHAPTER,
        voice=AuthorVoice.AUGMENTED,
        box_slug=box.slug,
        metadata={"book": "Architecture Cognitive"},
    )
    assert captured.inbox_path.exists()

    # 3. Figeage immuable vers L0 (vault/sources/YYYY/MM/) + SHA-256 + commit Git
    frozen = vault.freeze_to_l0(captured.inbox_path)
    assert not captured.inbox_path.exists()
    assert frozen.full_path.parent.parent.name == frozen.captured_at.strftime("%Y")
    assert frozen.full_path.parent.name == frozen.captured_at.strftime("%m")
    assert _git_commit_count(vault_dir) == initial_commits + 1

    # 4. Enregistrement de la Source L0 par événement `SOURCE_INGESTED`
    source = Source(
        source_id=frozen.source_id,
        file_path=frozen.relative_path,
        sha256_hash=frozen.sha256_hash,
        source_type=SourceType.BOOK_CHAPTER,
        author_voice=AuthorVoice.AUGMENTED,
        box_id=box.box_id,
        trust_tier=TrustTier.VERIFIED_REF,
        captured_at=frozen.captured_at,
    )
    store.ingest_source(source, actor_id="sleep_worker")

    # 5. Proposition d'un Claim avec citation exacte vérifiée dans L0, puis validation humaine
    quote = "Les synthèses générées par LLM doivent toujours être régénérables depuis L0."
    start, end = vault.locate_quote_in_l0(frozen.relative_path, quote)
    l0_text = vault.read_l0_text(frozen.relative_path)
    assert l0_text[start:end] == quote

    claim = Claim(
        claim_text="Toute synthèse LLM doit pouvoir être régénérée à partir de L0.",
        claim_type=ClaimType.PROCEDURE,
        voice=AuthorVoice.AUGMENTED,
        author_id="sleep_worker",
        source_id=source.source_id,
        evidence_quote=quote,
        evidence_char_start=start,
        evidence_char_end=end,
        box_id=box.box_id,
        review_status=ReviewStatus.UNVALIDATED,
    )
    store.propose_claim(claim, actor_id="sleep_worker")
    store.validate_claim(claim.claim_id, actor_id="user", rationale="Principe fondateur validé.")

    # Export JSONL des événements dans le Vault
    backup_file = vault.export_events_backup(store)
    assert backup_file.exists()

    # 6. Capture de l'état SQLite avant replay, puis reconstruction complète depuis `memory_events`
    expected_state = store.snapshot_state()
    assert len(expected_state["sources"]) == 1
    assert len(expected_state["claims"]) == 1
    assert expected_state["claims"][0]["review_status"] == ReviewStatus.VALIDATED.value

    replayed_events = store.rebuild_projections()
    assert replayed_events == 4  # BOX_CREATED, SOURCE_INGESTED, CLAIM_PROPOSED, CLAIM_VALIDATED
    assert store.snapshot_state() == expected_state

    # 7. Vérification finale de l'intégrité SHA-256 du fichier L0 sur disque
    assert vault.verify_source_integrity(
        expected_state["sources"][0]["file_path"],
        expected_state["sources"][0]["sha256_hash"],
    )
    db.dispose()
