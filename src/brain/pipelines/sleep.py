"""Pipeline offline / Sleep v1.2.1 — Étapes 1 à 6 bornées (avec juge NLI inter-familles) & reprise."""

from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select

from brain.core.service import BrainService
from brain.domain.models import Claim, ClaimEvidence, Source, SourceSegment
from brain.domain.ontology import (
    AuthorVoice,
    CaptureChannel,
    DomainSensitivity,
    EpistemicMode,
    ExtractionPolicy,
    NliVerdict,
    ReviewState,
    SegmentOriginKind,
    SegmentSpeaker,
    SourceType,
    TrustTier,
    format_utc_iso,
)
from brain.pipelines.llm_gateway import BudgetExceededError, LLMGateway, NLIGateway
from brain.pipelines.verifiers import verify_entailment_nli, verify_quote_in_segment
from brain.retrieval.embedder import Embedder
from brain.retrieval.hybrid_search import index_claim, index_source_chunks
from brain.storage.database import (
    ActorRow,
    BoxRow,
    ClaimEvidenceRow,
    ClaimRow,
    DatabaseManager,
    SourcePipelineRow,
    SourceRow,
    SourceSegmentRow,
)
from brain.storage.event_store import EventStore
from brain.storage.segmenter import find_frontmatter_end


@dataclass
class SleepRunReport:
    """Bilan structuré et auditable d'une passe Sleep (étapes 1 à 6)."""

    frozen_from_inbox: int = 0
    chunked_sources: int = 0
    extracted_sources: int = 0
    skipped_passages_only: int = 0
    proposed_claims: int = 0
    quote_retries: int = 0
    nli_verified_claims: int = 0
    nli_rejected_claims: int = 0
    rejected_garbage: list[dict[str, str]] = field(default_factory=list)
    errors: list[dict[str, str]] = field(default_factory=list)
    budget_stopped: bool = False


def _upsert_pipeline_stage(
    db: DatabaseManager,
    *,
    source_id: str,
    stage: str,
    status: str,
    now_iso: str,
    error: str | None = None,
) -> None:
    with db.session() as session:
        row = session.get(SourcePipelineRow, (source_id, stage))
        if row is None:
            session.add(
                SourcePipelineRow(
                    source_id=source_id,
                    stage=stage,
                    status=status,
                    attempts=1,
                    last_error=error,
                    updated_at=now_iso,
                )
            )
        else:
            row.status = status
            row.attempts += 1
            row.last_error = error
            row.updated_at = now_iso


def _is_stage_done(db: DatabaseManager, source_id: str, stage: str) -> bool:
    with db.session() as session:
        row = session.get(SourcePipelineRow, (source_id, stage))
        return row is not None and row.status == "done"


def _freeze_pending_inbox_files(service: BrainService, report: SleepRunReport) -> None:
    """Étape 1 (`freeze_to_l0`) : fige les fichiers bruts encore présents dans `vault/inbox/`."""
    inbox_dir = service.vault.vault_dir / "inbox"
    if not inbox_dir.is_dir():
        return

    for md_file in sorted(inbox_dir.glob("*.md")):
        raw_text = md_file.read_text(encoding="utf-8", newline="")
        meta, _ = find_frontmatter_end(raw_text)
        actor_id = str(meta.get("actor_id") or "user:cli")
        source_type = SourceType(str(meta.get("source_type") or SourceType.USER_NOTE.value))
        sensitivity = DomainSensitivity(
            str(meta.get("sensitivity_level") or DomainSensitivity.NORMAL.value)
        )
        box_slug = meta.get("box_slug")
        box_id: str | None = None
        is_sensitive_box = False
        if isinstance(box_slug, str):
            with service.db.session() as session:
                b_row = (
                    session.execute(select(BoxRow).where(BoxRow.slug == box_slug))
                    .scalars()
                    .first()
                )
                if b_row is not None:
                    box_id = b_row.box_id
                    is_sensitive_box = bool(b_row.is_sensitive)

        frozen = service.vault.freeze_to_l0(
            md_file,
            is_sensitive_box=is_sensitive_box,
            box_slug=box_slug if isinstance(box_slug, str) else None,
        )
        target_store, _ = service._get_store_for_box(box_id)
        with service.db.session() as session:
            actor_row = session.get(ActorRow, actor_id)
        if actor_row is None:
            continue

        from brain.domain.ontology import ActorKind, derive_trust_tier
        from brain.storage.segmenter import segment_l0_markdown

        segments = segment_l0_markdown(
            frozen.full_text,
            source_id=frozen.source_id,
            source_type=source_type,
            actor_may_write_user_voice=bool(actor_row.may_write_user_voice),
        )
        source = Source(
            source_id=frozen.source_id,
            file_path=frozen.relative_path,
            sha256_hash=frozen.sha256_hash,
            source_type=source_type,
            source_origin=actor_id,
            capture_channel=CaptureChannel.CLI,
            actor_id=actor_id,
            box_id=box_id,
            sensitivity_level=sensitivity,
            trust_tier=derive_trust_tier(
                ActorKind(actor_row.actor_kind), CaptureChannel.CLI, source_type
            ),
            captured_at=frozen.captured_at,
        )
        target_store.ingest_source(source, segments, actor_id=actor_id)
        now_iso = format_utc_iso(service.clock())
        _upsert_pipeline_stage(
            target_store.db, source_id=source.source_id, stage="frozen", status="done", now_iso=now_iso
        )
        _upsert_pipeline_stage(
            target_store.db,
            source_id=source.source_id,
            stage="segmented",
            status="done",
            now_iso=now_iso,
        )
        report.frozen_from_inbox += 1


def _select_segments_for_extraction(
    policy: ExtractionPolicy,
    segments: list[SourceSegment],
) -> list[SourceSegment]:
    """Étape 3 (`select_for_extraction`, §6.C) : respecte `extraction_policy`."""
    if policy in (ExtractionPolicy.PASSAGES_ONLY, ExtractionPolicy.ON_DEMAND):
        return []
    if policy == ExtractionPolicy.OWN_SEGMENTS:
        return [s for s in segments if s.origin_kind == SegmentOriginKind.OWN]
    return list(segments)


def _verify_pending_source_evidences(
    service: BrainService,
    *,
    store: EventStore,
    src: SourceRow,
    nli_gateway: NLIGateway,
    sleep_actor_id: str,
    src_sensitivity: DomainSensitivity,
    report: SleepRunReport,
) -> bool:
    """Étape 6 rétroactive : évalue via NLI les preuves déjà proposées sans `nli_verdict`."""
    db = store.db
    with db.session() as session:
        rows = list(
            session.execute(
                select(ClaimEvidenceRow, ClaimRow)
                .join(ClaimRow, ClaimRow.claim_id == ClaimEvidenceRow.claim_id)
                .where(
                    ClaimEvidenceRow.source_id == src.source_id,
                    ClaimEvidenceRow.nli_verdict.is_(None),
                    ClaimRow.review_state != ReviewState.REJECTED.value,
                )
                .order_by(ClaimEvidenceRow.evidence_id.asc())
            ).all()
        )

    for ev_row, claim_row in rows:
        try:
            nli_res = verify_entailment_nli(
                nli_gateway,
                db=db,
                source_id=src.source_id,
                quote=ev_row.quote,
                claim_text=claim_row.claim_text,
                epistemic_mode=EpistemicMode(claim_row.epistemic_mode),
                attribution=claim_row.attribution,
                qualifier=claim_row.qualifier,
                sensitivity_level=src_sensitivity,
                extractor_model_id=claim_row.derived_by_model,
            )
        except BudgetExceededError:
            report.budget_stopped = True
            return False
        except (RuntimeError, ValueError, OSError) as exc:
            report.errors.append({"source_id": src.source_id, "error": str(exc)})
            _upsert_pipeline_stage(
                db,
                source_id=src.source_id,
                stage="nli_verified",
                status="failed",
                now_iso=format_utc_iso(service.clock()),
                error=str(exc),
            )
            return False

        updated_evidence = ClaimEvidence(
            evidence_id=ev_row.evidence_id,
            claim_id=ev_row.claim_id,
            source_id=ev_row.source_id,
            segment_id=ev_row.segment_id,
            quote=ev_row.quote,
            char_start=ev_row.char_start,
            char_end=ev_row.char_end,
            is_primary=bool(ev_row.is_primary),
            source_origin=ev_row.source_origin,
            nli_verdict=nli_res.verdict,
            nli_model_id=nli_res.model_id,
            verified_at=service.clock(),
        )
        store.verify_evidence(updated_evidence, actor_id=sleep_actor_id)
        if nli_res.passed:
            report.nli_verified_claims += 1
        else:
            report.nli_rejected_claims += 1

    return True


def _process_store_sources(
    service: BrainService,
    *,
    store: EventStore,
    gateway: LLMGateway,
    nli_gateway: NLIGateway | None,
    embedder: Embedder,
    sleep_actor_id: str,
    sensitive_box_slug: str | None,
    max_claims: int,
    max_retries: int,
    report: SleepRunReport,
) -> None:
    db = store.db
    with db.session() as session:
        sources = list(
            session.execute(select(SourceRow).order_by(SourceRow.captured_at.asc())).scalars().all()
        )

    for src in sources:
        if report.proposed_claims >= max_claims:
            break

        now_iso = format_utc_iso(service.clock())
        # Étape 2 (`segment_and_chunk`)
        if not _is_stage_done(db, src.source_id, "chunked"):
            index_source_chunks(
                db,
                service.vault,
                src.source_id,
                embedder,
                sensitive_box_slug=sensitive_box_slug,
                clock=service.clock,
            )
            _upsert_pipeline_stage(
                db, source_id=src.source_id, stage="chunked", status="done", now_iso=now_iso
            )
            report.chunked_sources += 1

        quote_done = _is_stage_done(db, src.source_id, "quote_verified")
        nli_done = _is_stage_done(db, src.source_id, "nli_verified")
        if quote_done and (nli_gateway is None or nli_done):
            continue

        src_sensitivity = (
            DomainSensitivity.SENSITIVE
            if sensitive_box_slug is not None
            else DomainSensitivity(src.sensitivity_level)
        )
        if quote_done and nli_gateway is not None and not nli_done:
            ok = _verify_pending_source_evidences(
                service,
                store=store,
                src=src,
                nli_gateway=nli_gateway,
                sleep_actor_id=sleep_actor_id,
                src_sensitivity=src_sensitivity,
                report=report,
            )
            if report.budget_stopped:
                return
            if ok:
                _upsert_pipeline_stage(
                    db,
                    source_id=src.source_id,
                    stage="nli_verified",
                    status="done",
                    now_iso=format_utc_iso(service.clock()),
                )
            continue

        policy = ExtractionPolicy(src.extraction_policy)
        with db.session() as session:
            seg_rows = list(
                session.execute(
                    select(SourceSegmentRow)
                    .where(SourceSegmentRow.source_id == src.source_id)
                    .order_by(SourceSegmentRow.seg_index.asc())
                )
                .scalars()
                .all()
            )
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

        # Étape 3 (`select_for_extraction`)
        selected = _select_segments_for_extraction(policy, segments)
        if not selected:
            if policy in (ExtractionPolicy.PASSAGES_ONLY, ExtractionPolicy.ON_DEMAND):
                report.skipped_passages_only += 1
            _upsert_pipeline_stage(
                db, source_id=src.source_id, stage="extracted", status="done", now_iso=now_iso
            )
            _upsert_pipeline_stage(
                db, source_id=src.source_id, stage="quote_verified", status="done", now_iso=now_iso
            )
            if nli_gateway is not None:
                ok = _verify_pending_source_evidences(
                    service,
                    store=store,
                    src=src,
                    nli_gateway=nli_gateway,
                    sleep_actor_id=sleep_actor_id,
                    src_sensitivity=src_sensitivity,
                    report=report,
                )
                if report.budget_stopped:
                    return
                if ok:
                    _upsert_pipeline_stage(
                        db,
                        source_id=src.source_id,
                        stage="nli_verified",
                        status="done",
                        now_iso=format_utc_iso(service.clock()),
                    )
            continue

        full_l0_text = service.vault.read_l0_text(
            src.file_path, sensitive_box_slug=sensitive_box_slug
        )

        # Étapes 4 & 5 (`extract_claims` + `verify_quote_deterministic` avec max 2 retries -> garbage)
        source_had_error = False
        for seg in selected:
            remaining = max_claims - report.proposed_claims
            if remaining <= 0:
                break

            seg_text = full_l0_text[seg.char_start : seg.char_end]
            feedback: str | None = None
            verified_batch: list[tuple] = []
            unverified_quotes: list[str] = []

            for attempt in range(max_retries + 1):
                try:
                    call_res = gateway.extract_claims(
                        db=db,
                        source_id=src.source_id,
                        segment_text=seg_text,
                        sensitivity_level=src_sensitivity,
                        max_claims=remaining,
                        retry_feedback=feedback,
                    )
                except BudgetExceededError:
                    report.budget_stopped = True
                    return
                except (RuntimeError, ValueError, OSError) as exc:
                    source_had_error = True
                    report.errors.append({"source_id": src.source_id, "error": str(exc)})
                    _upsert_pipeline_stage(
                        db,
                        source_id=src.source_id,
                        stage="extracted",
                        status="failed",
                        now_iso=format_utc_iso(service.clock()),
                        error=str(exc),
                    )
                    break

                verified_batch = []
                unverified_quotes = []
                for cand in call_res.candidates:
                    qres = verify_quote_in_segment(full_l0_text, seg, cand.evidence_quote)
                    if qres.verified and qres.char_start is not None and qres.char_end is not None:
                        verified_batch.append((cand, qres, call_res))
                    else:
                        unverified_quotes.append(cand.evidence_quote)

                if not unverified_quotes:
                    break

                if attempt < max_retries:
                    report.quote_retries += 1
                    feedback = (
                        "Les citations suivantes ne figurent pas mot pour mot dans le segment : "
                        + " | ".join(unverified_quotes)
                        + ". Copie uniquement des extraits exacts."
                    )

            if source_had_error:
                break

            # Après `max_retries`, toute citation encore fausse est rejetée comme `garbage` (audit)
            for bad_quote in unverified_quotes:
                report.rejected_garbage.append(
                    {
                        "source_id": src.source_id,
                        "segment_id": seg.segment_id,
                        "bad_quote": bad_quote,
                        "reason": "quote_verification_failed_after_retries",
                    }
                )

            # Étape 6 (`verify_entailment_nli`) puis persistance et indexation des claims soutenus
            for cand, qres, call_res in verified_batch:
                if report.proposed_claims >= max_claims:
                    break

                matched_quote = qres.matched_quote or cand.evidence_quote
                nli_verdict: NliVerdict | None = None
                nli_model_id: str | None = None
                if nli_gateway is not None:
                    try:
                        nli_res = verify_entailment_nli(
                            nli_gateway,
                            db=db,
                            source_id=src.source_id,
                            quote=matched_quote,
                            claim_text=cand.claim_text,
                            epistemic_mode=cand.epistemic_mode,
                            attribution=cand.attribution,
                            qualifier=cand.qualifier,
                            sensitivity_level=src_sensitivity,
                            extractor_model_id=call_res.model_id,
                        )
                    except BudgetExceededError:
                        report.budget_stopped = True
                        return
                    except (RuntimeError, ValueError, OSError) as exc:
                        source_had_error = True
                        report.errors.append({"source_id": src.source_id, "error": str(exc)})
                        _upsert_pipeline_stage(
                            db,
                            source_id=src.source_id,
                            stage="nli_verified",
                            status="failed",
                            now_iso=format_utc_iso(service.clock()),
                            error=str(exc),
                        )
                        break

                    if not nli_res.passed:
                        report.nli_rejected_claims += 1
                        report.rejected_garbage.append(
                            {
                                "source_id": src.source_id,
                                "segment_id": seg.segment_id,
                                "claim_text": cand.claim_text,
                                "bad_quote": matched_quote,
                                "nli_verdict": nli_res.verdict.value,
                                "nli_model_id": nli_res.model_id,
                                "reason": nli_res.rejected_reason or "nli_rejected",
                            }
                        )
                        continue
                    nli_verdict = nli_res.verdict
                    nli_model_id = nli_res.model_id
                    report.nli_verified_claims += 1

                author_ref = (
                    "user" if seg.voice == AuthorVoice.USER else f"source:{src.source_id}"
                )
                from brain.domain.ontology import EpistemicClass

                ep_class = (
                    EpistemicClass.EXPLORATORY
                    if src.trust_tier == TrustTier.AGENT_SUBMITTED.value
                    else EpistemicClass.STANDARD
                )
                claim_sens = (
                    DomainSensitivity.SENSITIVE
                    if sensitive_box_slug is not None
                    else cand.domain_sensitivity
                )
                now = service.clock()
                claim = Claim(
                    claim_text=cand.claim_text,
                    claim_type=cand.claim_type,
                    user_stance=cand.user_stance if seg.voice == AuthorVoice.USER else None,
                    epistemic_mode=cand.epistemic_mode,
                    attribution=cand.attribution,
                    qualifier=cand.qualifier,
                    voice=seg.voice,
                    proposed_by=sleep_actor_id,
                    author_ref=author_ref,
                    box_id=src.box_id,
                    scope=cand.scope,
                    domain_sensitivity=claim_sens,
                    review_state=ReviewState.UNREVIEWED,
                    epistemic_class=ep_class,
                    derived_by_model=call_res.model_id,
                    derived_by_prompt=call_res.prompt_version,
                    derived_by_version="1.2.1",
                    valid_from=cand.valid_from,
                    valid_to=cand.valid_to,
                    learned_at=now,
                )
                evidence = ClaimEvidence(
                    claim_id=claim.claim_id,
                    source_id=src.source_id,
                    segment_id=seg.segment_id,
                    quote=matched_quote,
                    char_start=qres.char_start,
                    char_end=qres.char_end,
                    is_primary=True,
                    source_origin=src.source_origin,
                    nli_verdict=nli_verdict,
                    nli_model_id=nli_model_id,
                    verified_at=now,
                )
                store.propose_claim(claim, evidence, actor_id=sleep_actor_id)
                index_claim(db, claim.claim_id, embedder, clock=service.clock)
                report.proposed_claims += 1

        if not source_had_error:
            done_iso = format_utc_iso(service.clock())
            _upsert_pipeline_stage(
                db, source_id=src.source_id, stage="extracted", status="done", now_iso=done_iso
            )
            _upsert_pipeline_stage(
                db, source_id=src.source_id, stage="quote_verified", status="done", now_iso=done_iso
            )
            if nli_gateway is not None:
                ok = _verify_pending_source_evidences(
                    service,
                    store=store,
                    src=src,
                    nli_gateway=nli_gateway,
                    sleep_actor_id=sleep_actor_id,
                    src_sensitivity=src_sensitivity,
                    report=report,
                )
                if report.budget_stopped:
                    return
                if ok:
                    _upsert_pipeline_stage(
                        db,
                        source_id=src.source_id,
                        stage="nli_verified",
                        status="done",
                        now_iso=format_utc_iso(service.clock()),
                    )
            report.extracted_sources += 1


def run_sleep(
    service: BrainService,
    *,
    gateway: LLMGateway,
    embedder: Embedder,
    nli_gateway: NLIGateway | None = None,
    sleep_actor_id: str = "sleep_worker",
    box_id: str | None = None,
    max_claims: int | None = None,
    max_retries: int | None = None,
) -> SleepRunReport:
    """Exécute les étapes 1 à 6 du Sleep (avec NLI inter-familles) de façon bornée et idempotente."""
    report = SleepRunReport()
    effective_nli: NLIGateway | None = (
        nli_gateway if nli_gateway is not None else (gateway if isinstance(gateway, NLIGateway) else None)
    )
    effective_max_claims = (
        service.settings.sleep_max_claims_per_run if max_claims is None else max_claims
    )
    effective_retries = (
        service.settings.sleep_max_quote_retries if max_retries is None else max_retries
    )

    _freeze_pending_inbox_files(service, report)

    if box_id is not None:
        target_store, box_row = service._get_store_for_box(box_id)
        if box_row and box_row.is_sensitive:
            service._sync_actor_to_silo(target_store, sleep_actor_id)
        _process_store_sources(
            service,
            store=target_store,
            gateway=gateway,
            nli_gateway=effective_nli,
            embedder=embedder,
            sleep_actor_id=sleep_actor_id,
            sensitive_box_slug=box_row.slug if (box_row and box_row.is_sensitive) else None,
            max_claims=effective_max_claims,
            max_retries=effective_retries,
            report=report,
        )
        return report

    # Base principale + silos sensibles actifs (chacun isolé)
    _process_store_sources(
        service,
        store=service.store,
        gateway=gateway,
        nli_gateway=effective_nli,
        embedder=embedder,
        sleep_actor_id=sleep_actor_id,
        sensitive_box_slug=None,
        max_claims=effective_max_claims,
        max_retries=effective_retries,
        report=report,
    )

    if not report.budget_stopped and report.proposed_claims < effective_max_claims:
        with service.db.session() as session:
            sens_boxes = list(
                session.execute(
                    select(BoxRow).where(BoxRow.is_sensitive == 1, BoxRow.status != "purged")
                )
                .scalars()
                .all()
            )
        for box_row in sens_boxes:
            silo_file = Path(service.settings.sensitive_db_dir / f"box_{box_row.slug}.sqlite")
            if not silo_file.exists():
                continue
            silo_store = service._open_sensitive_silo(box_row.slug)
            service._sync_actor_to_silo(silo_store, sleep_actor_id)
            _process_store_sources(
                service,
                store=silo_store,
                gateway=gateway,
                nli_gateway=effective_nli,
                embedder=embedder,
                sleep_actor_id=sleep_actor_id,
                sensitive_box_slug=box_row.slug,
                max_claims=effective_max_claims,
                max_retries=effective_retries,
                report=report,
            )
            if report.budget_stopped or report.proposed_claims >= effective_max_claims:
                break

    return report
