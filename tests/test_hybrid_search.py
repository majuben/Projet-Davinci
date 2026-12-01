"""Tests de l'indexation hybride FTS5 + sqlite-vec, RRF et isolation Box (Étape 2.2)."""

from pathlib import Path

from brain.config import BrainSettings
from brain.core import BrainService
from brain.domain import (
    Actor,
    ActorKind,
    CaptureChannel,
    ClaimScope,
    ClaimType,
    RejectionKind,
    SourceType,
    UserStance,
)
from brain.pipelines import import_local
from brain.retrieval import (
    DeterministicHashEmbedder,
    SearchFilters,
    index_all_claims,
    index_claim,
    index_source_chunks,
    search_memory,
)
from brain.storage import ClaimEmbeddingRow, EmbeddingModelRow


def test_hybrid_search_claims_rrf_isolation_and_garbage_exclusion(tmp_path: Path):
    settings = BrainSettings(
        _env_file=None,
        data_dir=tmp_path / "data",
        vault_dir=tmp_path / "vault",
        vault_sensitive_dir=tmp_path / "vault-sensitive",
        db_path=tmp_path / "data" / "brain.db",
        vault_git_auto_commit=False,
    )
    svc = BrainService(settings)
    svc.register_actor(
        Actor(
            actor_id="user:cli",
            actor_kind=ActorKind.HUMAN_CHANNEL,
            may_write_user_voice=True,
            may_resolve=True,
        )
    )
    svc.register_actor(
        Actor(actor_id="sleep_worker", actor_kind=ActorKind.SYSTEM),
        by_actor_id="user:cli",
    )

    box_a = svc.create_box(slug="box-a", display_name="Box A", actor_id="user:cli")
    box_b = svc.create_box(slug="box-b", display_name="Box B", actor_id="user:cli")

    src_a, segs_a, _ = svc.capture_and_freeze(
        "La mémoire hybride utilise SQLite FTS5 et sqlite-vec.\n"
        "Ligne bruit à rejeter comme garbage.",
        source_type=SourceType.USER_NOTE,
        capture_channel=CaptureChannel.CLI,
        actor_id="user:cli",
        box_id=box_a.box_id,
    )
    src_b, segs_b, _ = svc.capture_and_freeze(
        "Secret local de la Box B sur Kubernetes.\n"
        "Principe transversal de sauvegarde chiffrée hors site.",
        source_type=SourceType.USER_NOTE,
        capture_channel=CaptureChannel.CLI,
        actor_id="user:cli",
        box_id=box_b.box_id,
    )

    c_a_keep, _ = svc.propose_claim_from_segment(
        claim_text="La mémoire hybride repose sur SQLite FTS5 et sqlite-vec.",
        claim_type=ClaimType.DECISION,
        source_id=src_a.source_id,
        segment=segs_a[0],
        evidence_quote="SQLite FTS5 et sqlite-vec",
        actor_id="user:cli",
        author_ref="user",
        box_id=box_a.box_id,
        user_stance=UserStance.DECISION,
    )
    c_a_garbage, _ = svc.propose_claim_from_segment(
        claim_text="Ligne bruit SQLite FTS5 inutile.",
        claim_type=ClaimType.FACT,
        source_id=src_a.source_id,
        segment=segs_a[0],
        evidence_quote="Ligne bruit à rejeter comme garbage.",
        actor_id="sleep_worker",
        author_ref=f"source:{src_a.source_id}",
        box_id=box_a.box_id,
    )
    svc.reject_claim(
        c_a_garbage.claim_id, RejectionKind.GARBAGE, actor_id="user:cli", box_id=box_a.box_id
    )

    c_b_local, _ = svc.propose_claim_from_segment(
        claim_text="En Box B on déploie Kubernetes avec SQLite.",
        claim_type=ClaimType.DECISION,
        source_id=src_b.source_id,
        segment=segs_b[0],
        evidence_quote="Secret local de la Box B sur Kubernetes.",
        actor_id="user:cli",
        author_ref="user",
        box_id=box_b.box_id,
        user_stance=UserStance.DECISION,
    )
    c_b_global, _ = svc.propose_claim_from_segment(
        claim_text="Toujours tester les sauvegardes SQLite hors site.",
        claim_type=ClaimType.PROCEDURE,
        source_id=src_b.source_id,
        segment=segs_b[0],
        evidence_quote="Principe transversal de sauvegarde chiffrée hors site.",
        actor_id="user:cli",
        author_ref="user",
        box_id=box_b.box_id,
        scope=ClaimScope.GLOBAL_TRANSVERSAL,
        user_stance=UserStance.DECISION,
    )

    embedder = DeterministicHashEmbedder(dim=128)
    indexed_count = index_all_claims(svc.db, embedder)
    assert indexed_count == 3  # le garbage n'est pas indexé

    # Vérifie le suivi versionné `embedding_models` + `claim_embeddings`
    with svc.db.session() as session:
        model_row = session.get(EmbeddingModelRow, embedder.model_id)
        assert model_row is not None and model_row.active == 1
        assert session.get(ClaimEmbeddingRow, c_a_keep.claim_id) is not None
        assert session.get(ClaimEmbeddingRow, c_a_garbage.claim_id) is None

    # Recherche dans Box A (sans accent -> teste remove_diacritics 2 sur 'memoire')
    hits_a = search_memory(
        svc.db,
        "memoire hybride SQLite FTS5",
        embedder,
        lane="claims",
        active_box_id=box_a.box_id,
        limit=10,
    )
    hit_ids_a = [h.claim_id for h in hits_a]
    assert c_a_keep.claim_id in hit_ids_a
    assert c_b_global.claim_id in hit_ids_a  # global_transversal remonte partout
    assert c_b_local.claim_id not in hit_ids_a  # box_local Box B isolée
    assert c_a_garbage.claim_id not in hit_ids_a  # garbage invisible partout

    # Filtre par voice='user' et scope='global_transversal'
    hits_global = search_memory(
        svc.db,
        "sauvegardes SQLite",
        embedder,
        lane="claims",
        active_box_id=box_a.box_id,
        filters=SearchFilters(voice="user", scope=ClaimScope.GLOBAL_TRANSVERSAL.value),
    )
    assert [h.claim_id for h in hits_global] == [c_b_global.claim_id]

    # Réindexation individuelle d'un claim nouvellement rejeté garbage le retire des index
    index_claim(svc.db, c_a_garbage.claim_id, embedder)
    assert (
        c_a_garbage.claim_id
        not in [
            h.claim_id
            for h in search_memory(
                svc.db, "bruit", embedder, lane="claims", active_box_id=box_a.box_id
            )
        ]
    )
    svc.close()


def test_passages_lane_indexes_and_searches_imported_book_without_claims(tmp_path: Path):
    settings = BrainSettings(
        _env_file=None,
        data_dir=tmp_path / "data",
        vault_dir=tmp_path / "vault",
        vault_sensitive_dir=tmp_path / "vault-sensitive",
        db_path=tmp_path / "data" / "brain.db",
        vault_git_auto_commit=False,
    )
    svc = BrainService(settings)
    svc.register_actor(
        Actor(
            actor_id="user:cli",
            actor_kind=ActorKind.HUMAN_CHANNEL,
            may_write_user_voice=True,
            may_resolve=True,
        )
    )

    book_md = tmp_path / "ddia_ch11.md"
    book_md.write_text(
        "Dans les systèmes orientés événements, le journal append-only est la source de vérité.\n"
        "Les index secondaires comme FTS5 sont de simples vues dérivées reconstructibles.",
        encoding="utf-8",
    )
    imported = import_local(
        svc,
        book_md,
        actor_id="user:cli",
        source_type=SourceType.BOOK_CHAPTER,
    )

    embedder = DeterministicHashEmbedder(dim=128)
    n_chunks = index_source_chunks(svc.db, svc.vault, imported.source.source_id, embedder)
    assert n_chunks >= 1

    passage_hits = search_memory(
        svc.db,
        "journal append-only vues derivees",
        embedder,
        lane="passages",
        limit=5,
    )
    assert len(passage_hits) >= 1
    assert passage_hits[0].source_id == imported.source.source_id
    assert "append-only" in passage_hits[0].passage_text
    assert imported.frozen.full_text[
        passage_hits[0].char_start : passage_hits[0].char_end
    ] == passage_hits[0].passage_text

    svc.close()
