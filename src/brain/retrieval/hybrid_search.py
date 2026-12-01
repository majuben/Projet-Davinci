"""Indexation dérivée & recherche hybride pure (FTS5 + sqlite-vec + RRF k=60, zéro LLM)."""

import re
import sqlite3
from dataclasses import dataclass
from typing import Any, Literal

import sqlite_vec
from sqlalchemy import select

from brain.domain.ontology import (
    ClaimScope,
    ClockFn,
    RejectionKind,
    ReviewState,
    format_utc_iso,
    generate_uuidv7,
    utc_now,
)
from brain.retrieval.embedder import Embedder, ensure_active_embedding_model
from brain.storage.database import (
    ClaimEmbeddingRow,
    ClaimEvidenceRow,
    ClaimRow,
    DatabaseManager,
    SourceChunkRow,
    SourceRow,
    SourceSegmentRow,
)
from brain.storage.segmenter import chunk_l0_segments
from brain.storage.vault_fs import VaultManager

_FTS_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_QUERY_STOPWORDS = frozenset(
    {
        "le", "la", "les", "un", "une", "des", "du", "de", "d", "et", "ou", "en",
        "dans", "sur", "pour", "par", "avec", "sans", "est", "sont", "au", "aux",
        "ce", "cet", "cette", "ces", "qui", "que", "quoi", "quel", "quelle",
        "quels", "quelles", "comment", "pourquoi", "quand", "il", "elle", "on",
        "the", "a", "an", "and", "or", "in", "of", "to", "for", "with",
        "is", "are", "was", "were", "what", "who", "how", "why", "when", "do",
        "dyal", "f", "w", "men", "mn", "had",
    }
)


@dataclass(frozen=True)
class SearchFilters:
    """Filtres optionnels pour `search_memory` (§7.1)."""

    voice: str | None = None
    box_id: str | None = None
    scope: str | None = None
    claim_type: str | None = None
    review_state: str | None = None
    epistemic_class: str | None = None
    include_refuted: bool = False
    valid_at: str | None = None


@dataclass(frozen=True)
class ClaimSearchHit:
    claim_id: str
    claim_text: str
    evidence_quote: str
    source_id: str
    segment_id: str
    char_start: int
    char_end: int
    voice: str
    claim_type: str
    review_state: str
    rejection_kind: str | None
    scope: str
    box_id: str | None
    epistemic_class: str
    domain_sensitivity: str
    needs_recheck: bool
    rrf_score: float
    fts_rank: int | None
    vec_rank: int | None
    vec_distance: float | None = None


@dataclass(frozen=True)
class PassageSearchHit:
    chunk_id: str
    source_id: str
    segment_id: str | None
    char_start: int
    char_end: int
    passage_text: str
    source_origin: str
    trust_tier: str
    box_id: str | None
    rrf_score: float
    fts_rank: int | None
    vec_rank: int | None
    vec_distance: float | None = None


def _build_fts_query(query: str) -> str | None:
    """Construit une requête FTS5 sûre (OR entre tokens significatifs) sans erreur de syntaxe."""
    tokens = _FTS_TOKEN_RE.findall(query)
    if not tokens:
        return None
    meaningful = [t for t in tokens if t.lower() not in _QUERY_STOPWORDS and len(t) >= 2]
    selected = meaningful or tokens
    return " OR ".join(f'"{tok}"' for tok in dict.fromkeys(selected))


def _serialize_vec(vec: list[float]) -> bytes:
    return sqlite_vec.serialize_float32(vec)


# ----------------------------------------------------------------------
# Indexation DÉRIVÉE (reconstructible depuis L0 / L1)
# ----------------------------------------------------------------------


def index_claim(
    db: DatabaseManager,
    claim_id: str,
    embedder: Embedder,
    *,
    clock: ClockFn = utc_now,
) -> bool:
    """Indexe un claim dans `claims_fts`, `claims_vec` et `claim_embeddings`."""
    model_id = ensure_active_embedding_model(db, embedder, clock=clock)
    with db.session() as session:
        claim = session.get(ClaimRow, claim_id)
        if claim is None:
            return False

        # `garbage` reste invisible partout (§2.4)
        is_garbage = (
            claim.review_state == ReviewState.REJECTED.value
            and claim.rejection_kind == RejectionKind.GARBAGE.value
        )
        ev = (
            session.execute(
                select(ClaimEvidenceRow)
                .where(ClaimEvidenceRow.claim_id == claim_id)
                .order_by(ClaimEvidenceRow.is_primary.desc(), ClaimEvidenceRow.evidence_id.asc())
            )
            .scalars()
            .first()
        )
        quote = ev.quote if ev is not None else ""

    raw_conn = db.engine.raw_connection()
    try:
        cur = raw_conn.cursor()
        cur.execute("DELETE FROM claims_fts WHERE claim_id = ?", (claim_id,))
        cur.execute("DELETE FROM claims_vec WHERE claim_id = ?", (claim_id,))
        if not is_garbage:
            vec = embedder.embed_passages([claim.claim_text])[0]
            cur.execute(
                "INSERT INTO claims_fts (claim_id, claim_text, evidence_quote) VALUES (?, ?, ?)",
                (claim_id, claim.claim_text, quote),
            )
            cur.execute(
                "INSERT INTO claims_vec (claim_id, embedding) VALUES (?, ?)",
                (claim_id, _serialize_vec(vec)),
            )
        raw_conn.commit()
    finally:
        raw_conn.close()

    with db.session() as session:
        existing_emb = session.get(ClaimEmbeddingRow, claim_id)
        if is_garbage:
            if existing_emb is not None:
                session.delete(existing_emb)
        else:
            now_iso = format_utc_iso(clock())
            if existing_emb is None:
                session.add(
                    ClaimEmbeddingRow(
                        claim_id=claim_id,
                        embedding_model_id=model_id,
                        created_at=now_iso,
                    )
                )
            else:
                existing_emb.embedding_model_id = model_id
                existing_emb.created_at = now_iso
    return not is_garbage


def index_all_claims(
    db: DatabaseManager,
    embedder: Embedder,
    *,
    clock: ClockFn = utc_now,
) -> int:
    """Réindexe tous les claims non-garbage présents en base."""
    with db.session() as session:
        claim_ids = list(session.execute(select(ClaimRow.claim_id)).scalars().all())
    count = 0
    for cid in claim_ids:
        if index_claim(db, cid, embedder, clock=clock):
            count += 1
    return count


def index_source_chunks(
    db: DatabaseManager,
    vault: VaultManager,
    source_id: str,
    embedder: Embedder,
    *,
    sensitive_box_slug: str | None = None,
    chunk_size: int = 900,
    chunk_overlap: int = 150,
    clock: ClockFn = utc_now,
) -> int:
    """Découpe les segments L0 d'une source et indexe la voie `passages` (`chunks_fts` + `chunks_vec`)."""
    model_id = ensure_active_embedding_model(db, embedder, clock=clock)
    with db.session() as session:
        src = session.get(SourceRow, source_id)
        if src is None:
            return 0
        seg_rows = (
            session.execute(
                select(SourceSegmentRow)
                .where(SourceSegmentRow.source_id == source_id)
                .order_by(SourceSegmentRow.seg_index.asc())
            )
            .scalars()
            .all()
        )
        old_chunk_ids = list(
            session.execute(
                select(SourceChunkRow.chunk_id).where(SourceChunkRow.source_id == source_id)
            )
            .scalars()
            .all()
        )

    from brain.domain.models import SourceSegment
    from brain.domain.ontology import AuthorVoice, SegmentOriginKind, SegmentSpeaker

    segments = [
        SourceSegment(
            segment_id=r.segment_id,
            source_id=r.source_id,
            seg_index=r.seg_index,
            char_start=r.char_start,
            char_end=r.char_end,
            speaker=SegmentSpeaker(r.speaker),
            origin_kind=SegmentOriginKind(r.origin_kind),
            voice=AuthorVoice(r.voice),
            parser_version=r.parser_version,
        )
        for r in seg_rows
    ]
    full_text = vault.read_l0_text(src.file_path, sensitive_box_slug=sensitive_box_slug)
    spans = chunk_l0_segments(
        full_text, segments, chunk_size=chunk_size, chunk_overlap=chunk_overlap
    )

    # Nettoie d'abord les anciens chunks de cette source
    if old_chunk_ids:
        raw_conn = db.engine.raw_connection()
        try:
            cur = raw_conn.cursor()
            for cid in old_chunk_ids:
                cur.execute("DELETE FROM chunks_fts WHERE chunk_id = ?", (cid,))
                cur.execute("DELETE FROM chunks_vec WHERE chunk_id = ?", (cid,))
            raw_conn.commit()
        finally:
            raw_conn.close()

        with db.session() as session:
            for cid in old_chunk_ids:
                row = session.get(SourceChunkRow, cid)
                if row is not None:
                    session.delete(row)

    if not spans:
        return 0

    vectors = embedder.embed_passages([s.text for s in spans])
    new_rows: list[tuple[SourceChunkRow, str, list[float]]] = []
    for span, vec in zip(spans, vectors, strict=True):
        cid = generate_uuidv7()
        row = SourceChunkRow(
            chunk_id=cid,
            source_id=source_id,
            segment_id=span.segment_id,
            char_start=span.char_start,
            char_end=span.char_end,
            embedding_model_id=model_id,
        )
        new_rows.append((row, span.text, vec))

    with db.session() as session:
        for row, _txt, _vec in new_rows:
            session.add(row)

    raw_conn = db.engine.raw_connection()
    try:
        cur = raw_conn.cursor()
        for row, txt, vec in new_rows:
            cur.execute(
                "INSERT INTO chunks_fts (chunk_id, source_id, chunk_text) VALUES (?, ?, ?)",
                (row.chunk_id, source_id, txt),
            )
            cur.execute(
                "INSERT INTO chunks_vec (chunk_id, embedding) VALUES (?, ?)",
                (row.chunk_id, _serialize_vec(vec)),
            )
        raw_conn.commit()
    finally:
        raw_conn.close()

    return len(new_rows)


# ----------------------------------------------------------------------
# Recherche Hybride Pure (Zéro LLM) : FTS5 + sqlite-vec + RRF (k=60)
# ----------------------------------------------------------------------


def _is_box_visible(
    *,
    item_box_id: str | None,
    item_scope: str | None,
    active_box_id: str | None,
) -> bool:
    """Isolation stricte (§5.6) : `box_local` de `active_box` + `global_transversal`."""
    if item_scope == ClaimScope.GLOBAL_TRANSVERSAL.value:
        return True
    if active_box_id is None:
        return item_box_id is None
    return item_box_id == active_box_id


def _rrf_merge(
    fts_ids: list[str],
    vec_ids: list[str],
    *,
    rrf_k: int = 60,
) -> list[tuple[str, float, int | None, int | None]]:
    fts_rank_map = {doc_id: rank for rank, doc_id in enumerate(fts_ids, start=1)}
    vec_rank_map = {doc_id: rank for rank, doc_id in enumerate(vec_ids, start=1)}
    all_ids = set(fts_rank_map) | set(vec_rank_map)
    scored: list[tuple[str, float, int | None, int | None]] = []
    for doc_id in all_ids:
        fr = fts_rank_map.get(doc_id)
        vr = vec_rank_map.get(doc_id)
        score = (1.0 / (rrf_k + fr) if fr is not None else 0.0) + (
            1.0 / (rrf_k + vr) if vr is not None else 0.0
        )
        scored.append((doc_id, score, fr, vr))
    scored.sort(key=lambda item: (-item[1], item[0]))
    return scored


def search_memory(
    db: DatabaseManager,
    query: str,
    embedder: Embedder,
    *,
    lane: Literal["claims", "passages"] = "claims",
    active_box_id: str | None = None,
    filters: SearchFilters | None = None,
    limit: int = 10,
    rrf_k: int = 60,
) -> list[ClaimSearchHit] | list[PassageSearchHit]:
    """Recherche hybride FTS5 + sqlite-vec fusionnée par RRF (zéro LLM, §7.1 & §12 H1)."""
    db.ensure_search_indexes(embedder.dim)
    if not query or not query.strip():
        return []

    flt = filters or SearchFilters()
    effective_box_id = flt.box_id if flt.box_id is not None else active_box_id
    candidate_k = max(limit * 6, 50)
    query_vec = _serialize_vec(embedder.embed_query(query))
    fts_expr = _build_fts_query(query)

    if lane == "claims":
        return _search_claims_lane(
            db,
            fts_expr=fts_expr,
            query_vec=query_vec,
            candidate_k=candidate_k,
            effective_box_id=effective_box_id,
            flt=flt,
            limit=limit,
            rrf_k=rrf_k,
        )
    if lane == "passages":
        return _search_passages_lane(
            db,
            fts_expr=fts_expr,
            query_vec=query_vec,
            candidate_k=candidate_k,
            effective_box_id=effective_box_id,
            limit=limit,
            rrf_k=rrf_k,
        )
    raise ValueError(f"Voie de recherche inconnue : '{lane}' (attendu 'claims' ou 'passages').")


def _run_fts_and_vec(
    db: DatabaseManager,
    *,
    fts_table: str,
    vec_table: str,
    id_col: str,
    fts_expr: str | None,
    query_vec: bytes,
    candidate_k: int,
) -> tuple[list[str], list[str], dict[str, float]]:
    raw_conn = db.engine.raw_connection()
    fts_ids: list[str] = []
    vec_ids: list[str] = []
    vec_distances: dict[str, float] = {}
    try:
        cur = raw_conn.cursor()
        if fts_expr:
            try:
                rows = cur.execute(
                    f"SELECT {id_col} FROM {fts_table} "
                    f"WHERE {fts_table} MATCH ? ORDER BY bm25({fts_table}) LIMIT ?",
                    (fts_expr, candidate_k),
                ).fetchall()
                fts_ids = [r[0] for r in rows]
            except sqlite3.OperationalError:
                fts_ids = []

        vec_rows = cur.execute(
            f"SELECT {id_col}, distance FROM {vec_table} "
            f"WHERE embedding MATCH ? AND k = ? ORDER BY distance",
            (query_vec, candidate_k),
        ).fetchall()
        vec_ids = [r[0] for r in vec_rows]
        vec_distances = {r[0]: float(r[1]) for r in vec_rows}
    finally:
        raw_conn.close()
    return fts_ids, vec_ids, vec_distances


def _search_claims_lane(
    db: DatabaseManager,
    *,
    fts_expr: str | None,
    query_vec: bytes,
    candidate_k: int,
    effective_box_id: str | None,
    flt: SearchFilters,
    limit: int,
    rrf_k: int,
) -> list[ClaimSearchHit]:
    fts_ids, vec_ids, vec_distances = _run_fts_and_vec(
        db,
        fts_table="claims_fts",
        vec_table="claims_vec",
        id_col="claim_id",
        fts_expr=fts_expr,
        query_vec=query_vec,
        candidate_k=candidate_k,
    )
    merged = _rrf_merge(fts_ids, vec_ids, rrf_k=rrf_k)
    if not merged:
        return []

    ordered_ids = [cid for cid, *_ in merged]
    with db.session() as session:
        claim_rows = {
            r.claim_id: r
            for r in session.execute(
                select(ClaimRow).where(ClaimRow.claim_id.in_(ordered_ids))
            ).scalars()
        }
        ev_rows: dict[str, ClaimEvidenceRow] = {}
        for ev in session.execute(
            select(ClaimEvidenceRow)
            .where(ClaimEvidenceRow.claim_id.in_(ordered_ids))
            .order_by(ClaimEvidenceRow.is_primary.desc(), ClaimEvidenceRow.evidence_id.asc())
        ).scalars():
            ev_rows.setdefault(ev.claim_id, ev)

    hits: list[ClaimSearchHit] = []
    for cid, score, fr, vr in merged:
        claim = claim_rows.get(cid)
        ev = ev_rows.get(cid)
        if claim is None or ev is None:
            continue

        # Exclusion garbage partout ; exclusion refuted sauf demande explicite
        if claim.review_state == ReviewState.REJECTED.value:
            if claim.rejection_kind == RejectionKind.GARBAGE.value:
                continue
            if claim.rejection_kind == RejectionKind.REFUTED.value and not flt.include_refuted:
                continue

        if not _is_box_visible(
            item_box_id=claim.box_id,
            item_scope=claim.scope,
            active_box_id=effective_box_id,
        ):
            continue

        if flt.voice and claim.voice != flt.voice:
            continue
        if flt.scope and claim.scope != flt.scope:
            continue
        if flt.claim_type and claim.claim_type != flt.claim_type:
            continue
        if flt.review_state and claim.review_state != flt.review_state:
            continue
        if flt.epistemic_class and claim.epistemic_class != flt.epistemic_class:
            continue
        if flt.valid_at and claim.valid_to is not None and claim.valid_to < flt.valid_at:
            continue

        hits.append(
            ClaimSearchHit(
                claim_id=claim.claim_id,
                claim_text=claim.claim_text,
                evidence_quote=ev.quote,
                source_id=ev.source_id,
                segment_id=ev.segment_id,
                char_start=ev.char_start,
                char_end=ev.char_end,
                voice=claim.voice,
                claim_type=claim.claim_type,
                review_state=claim.review_state,
                rejection_kind=claim.rejection_kind,
                scope=claim.scope,
                box_id=claim.box_id,
                epistemic_class=claim.epistemic_class,
                domain_sensitivity=claim.domain_sensitivity,
                needs_recheck=bool(claim.needs_recheck),
                rrf_score=score,
                fts_rank=fr,
                vec_rank=vr,
                vec_distance=vec_distances.get(claim.claim_id),
            )
        )
        if len(hits) >= limit:
            break

    return hits


def _search_passages_lane(
    db: DatabaseManager,
    *,
    fts_expr: str | None,
    query_vec: bytes,
    candidate_k: int,
    effective_box_id: str | None,
    limit: int,
    rrf_k: int,
) -> list[PassageSearchHit]:
    fts_ids, vec_ids, vec_distances = _run_fts_and_vec(
        db,
        fts_table="chunks_fts",
        vec_table="chunks_vec",
        id_col="chunk_id",
        fts_expr=fts_expr,
        query_vec=query_vec,
        candidate_k=candidate_k,
    )
    merged = _rrf_merge(fts_ids, vec_ids, rrf_k=rrf_k)
    if not merged:
        return []

    ordered_ids = [cid for cid, *_ in merged]
    with db.session() as session:
        chunk_rows = {
            r.chunk_id: r
            for r in session.execute(
                select(SourceChunkRow).where(SourceChunkRow.chunk_id.in_(ordered_ids))
            ).scalars()
        }
        src_ids = {r.source_id for r in chunk_rows.values()}
        source_rows = {
            r.source_id: r
            for r in session.execute(select(SourceRow).where(SourceRow.source_id.in_(src_ids))).scalars()
        }

    # Récupère le texte des chunks directement depuis chunks_fts (table dérivée)
    raw_conn = db.engine.raw_connection()
    chunk_texts: dict[str, str] = {}
    try:
        cur = raw_conn.cursor()
        placeholders = ",".join("?" for _ in ordered_ids)
        rows = cur.execute(
            f"SELECT chunk_id, chunk_text FROM chunks_fts WHERE chunk_id IN ({placeholders})",
            tuple(ordered_ids),
        ).fetchall()
        chunk_texts = {r[0]: r[1] for r in rows}
    finally:
        raw_conn.close()

    hits: list[PassageSearchHit] = []
    for cid, score, fr, vr in merged:
        chunk = chunk_rows.get(cid)
        if chunk is None:
            continue
        src = source_rows.get(chunk.source_id)
        if src is None:
            continue
        if not _is_box_visible(
            item_box_id=src.box_id,
            item_scope=None,
            active_box_id=effective_box_id,
        ):
            continue

        hits.append(
            PassageSearchHit(
                chunk_id=chunk.chunk_id,
                source_id=chunk.source_id,
                segment_id=chunk.segment_id,
                char_start=chunk.char_start,
                char_end=chunk.char_end,
                passage_text=chunk_texts.get(chunk.chunk_id, ""),
                source_origin=src.source_origin,
                trust_tier=src.trust_tier,
                box_id=src.box_id,
                rrf_score=score,
                fts_rank=fr,
                vec_rank=vr,
                vec_distance=vec_distances.get(chunk.chunk_id),
            )
        )
        if len(hits) >= limit:
            break

    return hits


def get_claim_evidence_rows(db: DatabaseManager, claim_ids: list[str]) -> dict[str, Any]:
    """Utilitaire interne pour lire les lignes claims/evidence."""
    with db.session() as session:
        return {
            r.claim_id: r
            for r in session.execute(select(ClaimRow).where(ClaimRow.claim_id.in_(claim_ids))).scalars()
        }
