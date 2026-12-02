"""Event Store append-only v1.2.1 (`memory_events`) + rejeu intégral depuis JSONL + télémétrie."""

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from brain.domain.models import (
    Actor,
    Box,
    BoxBinding,
    Claim,
    ClaimEvidence,
    Concept,
    ConceptRelation,
    DigestItem,
    MemoryEvent,
    Relation,
    Source,
    SourceDependency,
    SourceSegment,
)
from brain.domain.ontology import (
    ActorKind,
    AuthorVoice,
    BoxStatus,
    ClaimScope,
    ClockFn,
    ConceptStatus,
    DigestItemStatus,
    EventType,
    OntologyViolationError,
    RejectionKind,
    RelationType,
    ReviewState,
    TensionStatus,
    format_utc_iso,
    utc_now,
)
from brain.domain.state_machine import (
    assert_actor_may_resolve,
    validate_box_transition,
    validate_claim_proposal,
    validate_claim_reopen,
    validate_review_transition,
    validate_tension_transition,
)
from brain.storage.database import (
    ActorRow,
    BoxBindingRow,
    BoxRow,
    ClaimConceptRow,
    ClaimEmbeddingRow,
    ClaimEvidenceRow,
    ClaimRow,
    ClaimUsageRow,
    ConceptRelationRow,
    ConceptRow,
    DatabaseManager,
    DigestItemRow,
    ExposureTelemetryRow,
    LearningStateRow,
    LLMUsageRow,
    MemoryEventRow,
    RelationRow,
    SessionBufferRow,
    SourceChunkRow,
    SourceDependencyRow,
    SourcePipelineRow,
    SourceRow,
    SourceSegmentRow,
)


class EventStoreError(RuntimeError):
    """Erreur levée lors de l'écriture ou du rejeu d'un événement."""


class EventStore:
    """Moteur Event Sourcing v1.2.1 : `BEGIN IMMEDIATE`, rejeu 100 % déterministe & JSONL."""

    def __init__(self, db: DatabaseManager, *, clock: ClockFn = utc_now) -> None:
        self.db = db
        self._clock = clock

    def _now_iso(self) -> str:
        return format_utc_iso(self._clock())

    # ------------------------------------------------------------------
    # Primitives append / replay / export & import JSONL
    # ------------------------------------------------------------------

    def append_event(self, event: MemoryEvent) -> MemoryEvent:
        """Écrit l'événement sous `BEGIN IMMEDIATE` et applique sa projection dans la même transaction."""
        with self.db.session(immediate=True) as session:
            seq = self._append_in_session(session, event)
        return event.model_copy(update={"seq": seq})

    def _append_in_session(self, session: Session, event: MemoryEvent) -> int:
        # Si ACTOR_REGISTERED, créer l'acteur avant l'insertion dans memory_events (FK actor_id)
        if event.event_type == EventType.ACTOR_REGISTERED:
            self._apply_event_to_projection(session, event)
            row = self._build_event_row(event)
            session.add(row)
            session.flush()
            return row.seq

        row = self._build_event_row(event)
        session.add(row)
        session.flush()
        self._apply_event_to_projection(session, event)
        session.flush()
        return row.seq

    @staticmethod
    def _build_event_row(event: MemoryEvent) -> MemoryEventRow:
        kwargs: dict[str, Any] = {
            "event_id": event.event_id,
            "schema_version": event.schema_version,
            "event_type": event.event_type.value,
            "actor_id": event.actor_id,
            "payload_json": json.dumps(event.payload, ensure_ascii=False, sort_keys=True),
            "created_at": format_utc_iso(event.created_at),
        }
        if event.seq is not None:
            kwargs["seq"] = event.seq
        return MemoryEventRow(**kwargs)

    def list_events(self) -> list[MemoryEvent]:
        """Retourne le journal canonique ordonné strictement par `seq ASC`."""
        with self.db.session() as session:
            rows = session.execute(
                select(MemoryEventRow).order_by(MemoryEventRow.seq.asc())
            ).scalars().all()
            return [
                MemoryEvent(
                    seq=row.seq,
                    event_id=row.event_id,
                    schema_version=row.schema_version,
                    event_type=EventType(row.event_type),
                    actor_id=row.actor_id,
                    payload=json.loads(row.payload_json),
                    created_at=row.created_at,
                )
                for row in rows
            ]

    def rebuild_projections(self, *, clear_operational: bool = False) -> int:
        """Rejoue 100 % de `memory_events` par `seq ASC` sans jamais appeler `now()`."""
        with self.db.session(immediate=True) as session:
            # Diffère la vérification FK jusqu'au COMMIT pour permettre de reconstruire `actors`
            session.execute(text("PRAGMA defer_foreign_keys = ON;"))
            # Sauvegarde temporaire des tables opérationnelles si on veut les préserver avec FK=ON
            saved_telemetry: list[dict[str, Any]] = []
            saved_buffer: list[dict[str, Any]] = []
            saved_pipeline: list[dict[str, Any]] = []
            if not clear_operational:
                saved_telemetry = [
                    {
                        "claim_id": r.claim_id,
                        "exposed_count": r.exposed_count,
                        "exposed_since_last_decision": r.exposed_since_last_decision,
                        "last_exposed_at": r.last_exposed_at,
                        "escalated_at": r.escalated_at,
                    }
                    for r in session.execute(select(ExposureTelemetryRow)).scalars()
                ]
                saved_buffer = [
                    {
                        "buffer_id": r.buffer_id,
                        "file_path": r.file_path,
                        "actor_id": r.actor_id,
                        "box_id": r.box_id,
                        "captured_at": r.captured_at,
                        "status": r.status,
                    }
                    for r in session.execute(select(SessionBufferRow)).scalars()
                ]
                saved_pipeline = [
                    {
                        "source_id": r.source_id,
                        "stage": r.stage,
                        "status": r.status,
                        "attempts": r.attempts,
                        "last_error": r.last_error,
                        "updated_at": r.updated_at,
                    }
                    for r in session.execute(select(SourcePipelineRow)).scalars()
                ]

            # Suppression dans l'ordre inverse des clés étrangères
            session.execute(delete(ExposureTelemetryRow))
            session.execute(delete(SessionBufferRow))
            session.execute(delete(SourcePipelineRow))
            if clear_operational:
                session.execute(delete(LLMUsageRow))

            session.execute(delete(ClaimEmbeddingRow))
            session.execute(delete(SourceChunkRow))
            session.execute(delete(ClaimConceptRow))
            session.execute(delete(ConceptRelationRow))
            session.execute(delete(LearningStateRow))
            session.execute(delete(DigestItemRow))
            session.execute(delete(RelationRow))
            session.execute(delete(ClaimUsageRow))
            session.execute(delete(ClaimEvidenceRow))
            session.execute(delete(ClaimRow))
            session.execute(delete(SourceDependencyRow))
            session.execute(delete(SourceSegmentRow))
            session.execute(delete(SourceRow))
            session.execute(delete(BoxBindingRow))
            session.execute(delete(ConceptRow))
            session.execute(delete(BoxRow))
            # `actors` est elle aussi reconstruite intégralement depuis ACTOR_REGISTERED
            session.execute(delete(ActorRow))
            session.flush()

            rows = session.execute(
                select(MemoryEventRow).order_by(MemoryEventRow.seq.asc())
            ).scalars().all()
            for row in rows:
                event = MemoryEvent(
                    seq=row.seq,
                    event_id=row.event_id,
                    schema_version=row.schema_version,
                    event_type=EventType(row.event_type),
                    actor_id=row.actor_id,
                    payload=json.loads(row.payload_json),
                    created_at=row.created_at,
                )
                self._apply_event_to_projection(session, event)
                session.flush()

            if not clear_operational:
                valid_claims = set(session.execute(select(ClaimRow.claim_id)).scalars().all())
                valid_actors = set(session.execute(select(ActorRow.actor_id)).scalars().all())
                valid_sources = set(session.execute(select(SourceRow.source_id)).scalars().all())
                for item in saved_telemetry:
                    if item["claim_id"] in valid_claims:
                        session.add(ExposureTelemetryRow(**item))
                for item in saved_buffer:
                    if item["actor_id"] in valid_actors:
                        session.add(SessionBufferRow(**item))
                for item in saved_pipeline:
                    if item["source_id"] in valid_sources:
                        session.add(SourcePipelineRow(**item))

            return len(rows)

    def export_events_jsonl(self, output_path: Path, *, since_seq: int | None = None) -> int:
        """Exporte le journal en JSONL en incluant obligatoirement `seq` et `schema_version`."""
        events = self.list_events()
        if since_seq is not None:
            events = [ev for ev in events if (ev.seq or 0) > since_seq]

        output_path.parent.mkdir(parents=True, exist_ok=True)
        with output_path.open("w", encoding="utf-8", newline="\n") as handle:
            for ev in events:
                line = {
                    "seq": ev.seq,
                    "event_id": ev.event_id,
                    "schema_version": ev.schema_version,
                    "event_type": ev.event_type.value,
                    "actor_id": ev.actor_id,
                    "payload": ev.payload,
                    "created_at": format_utc_iso(ev.created_at),
                }
                handle.write(json.dumps(line, ensure_ascii=False, sort_keys=True) + "\n")
        return len(events)

    def import_events_jsonl(self, input_path: Path, *, rebuild: bool = True) -> int:
        """Importe un JSONL par `seq ASC` sur une base vierge ou existante puis rejoue les projections."""
        if not input_path.exists():
            raise EventStoreError(f"Fichier JSONL introuvable : {input_path}")

        records: list[MemoryEvent] = []
        with input_path.open("r", encoding="utf-8", newline="") as handle:
            for raw_line in handle:
                stripped = raw_line.strip()
                if not stripped:
                    continue
                records.append(MemoryEvent(**json.loads(stripped)))

        records.sort(key=lambda e: (e.seq if e.seq is not None else 0, e.event_id))

        imported = 0
        with self.db.session(immediate=True) as session:
            existing_ids = set(session.execute(select(MemoryEventRow.event_id)).scalars().all())
            for event in records:
                if event.event_id in existing_ids:
                    continue
                if event.event_type == EventType.ACTOR_REGISTERED:
                    self._apply_event_to_projection(session, event)
                    session.flush()
                session.add(self._build_event_row(event))
                session.flush()
                existing_ids.add(event.event_id)
                imported += 1

        if rebuild and imported > 0:
            self.rebuild_projections(clear_operational=False)
        return imported

    def snapshot_state(self) -> dict[str, list[dict[str, Any]]]:
        """Instantané déterministe de toutes les tables de projection (vérification de rejeu)."""
        with self.db.session() as session:
            return {
                "actors": [
                    {
                        "actor_id": r.actor_id,
                        "actor_kind": r.actor_kind,
                        "may_write_user_voice": r.may_write_user_voice,
                        "may_resolve": r.may_resolve,
                        "api_key_hash": r.api_key_hash,
                        "revoked_at": r.revoked_at,
                        "created_at": r.created_at,
                    }
                    for r in session.execute(select(ActorRow).order_by(ActorRow.actor_id)).scalars()
                ],
                "boxes": [
                    {
                        "box_id": r.box_id,
                        "slug": r.slug,
                        "display_name": r.display_name,
                        "status": r.status,
                        "is_sensitive": r.is_sensitive,
                        "db_path": r.db_path,
                        "volatility_tier": r.volatility_tier,
                        "created_at": r.created_at,
                    }
                    for r in session.execute(select(BoxRow).order_by(BoxRow.box_id)).scalars()
                ],
                "box_bindings": [
                    {
                        "binding_id": r.binding_id,
                        "box_id": r.box_id,
                        "binding_type": r.binding_type,
                        "binding_value": r.binding_value,
                    }
                    for r in session.execute(
                        select(BoxBindingRow).order_by(BoxBindingRow.binding_id)
                    ).scalars()
                ],
                "sources": [
                    {
                        "source_id": r.source_id,
                        "file_path": r.file_path,
                        "attachment_path": r.attachment_path,
                        "sha256_hash": r.sha256_hash,
                        "source_type": r.source_type,
                        "source_origin": r.source_origin,
                        "capture_channel": r.capture_channel,
                        "actor_id": r.actor_id,
                        "box_id": r.box_id,
                        "sensitivity_level": r.sensitivity_level,
                        "trust_tier": r.trust_tier,
                        "extraction_policy": r.extraction_policy,
                        "captured_at": r.captured_at,
                    }
                    for r in session.execute(
                        select(SourceRow).order_by(SourceRow.source_id)
                    ).scalars()
                ],
                "source_segments": [
                    {
                        "segment_id": r.segment_id,
                        "source_id": r.source_id,
                        "seg_index": r.seg_index,
                        "char_start": r.char_start,
                        "char_end": r.char_end,
                        "speaker": r.speaker,
                        "origin_kind": r.origin_kind,
                        "voice": r.voice,
                        "parser_version": r.parser_version,
                    }
                    for r in session.execute(
                        select(SourceSegmentRow).order_by(
                            SourceSegmentRow.source_id, SourceSegmentRow.seg_index
                        )
                    ).scalars()
                ],
                "source_dependencies": [
                    {
                        "dep_id": r.dep_id,
                        "from_source_id": r.from_source_id,
                        "to_source_id": r.to_source_id,
                        "dependency_type": r.dependency_type,
                        "p_dep": r.p_dep,
                        "signals_json": r.signals_json,
                        "detector_version": r.detector_version,
                        "created_at": r.created_at,
                    }
                    for r in session.execute(
                        select(SourceDependencyRow).order_by(SourceDependencyRow.dep_id)
                    ).scalars()
                ],
                "claims": [
                    {
                        "claim_id": r.claim_id,
                        "claim_text": r.claim_text,
                        "claim_type": r.claim_type,
                        "user_stance": r.user_stance,
                        "epistemic_mode": r.epistemic_mode,
                        "attribution": r.attribution,
                        "qualifier": r.qualifier,
                        "voice": r.voice,
                        "proposed_by": r.proposed_by,
                        "author_ref": r.author_ref,
                        "box_id": r.box_id,
                        "scope": r.scope,
                        "domain_sensitivity": r.domain_sensitivity,
                        "volatility_override": r.volatility_override,
                        "review_state": r.review_state,
                        "rejection_kind": r.rejection_kind,
                        "refutation_rationale": r.refutation_rationale,
                        "epistemic_class": r.epistemic_class,
                        "needs_recheck": r.needs_recheck,
                        "expired_unreviewed": r.expired_unreviewed,
                        "derived_by_model": r.derived_by_model,
                        "derived_by_prompt": r.derived_by_prompt,
                        "derived_by_version": r.derived_by_version,
                        "valid_from": r.valid_from,
                        "valid_to": r.valid_to,
                        "learned_at": r.learned_at,
                    }
                    for r in session.execute(
                        select(ClaimRow).order_by(ClaimRow.claim_id)
                    ).scalars()
                ],
                "claim_evidence": [
                    {
                        "evidence_id": r.evidence_id,
                        "claim_id": r.claim_id,
                        "source_id": r.source_id,
                        "segment_id": r.segment_id,
                        "quote": r.quote,
                        "char_start": r.char_start,
                        "char_end": r.char_end,
                        "is_primary": r.is_primary,
                        "source_origin": r.source_origin,
                        "nli_verdict": r.nli_verdict,
                        "nli_model_id": r.nli_model_id,
                        "verified_at": r.verified_at,
                    }
                    for r in session.execute(
                        select(ClaimEvidenceRow).order_by(ClaimEvidenceRow.evidence_id)
                    ).scalars()
                ],
                "claim_usage": [
                    {
                        "claim_id": r.claim_id,
                        "cited_count": r.cited_count,
                        "last_cited_at": r.last_cited_at,
                    }
                    for r in session.execute(
                        select(ClaimUsageRow).order_by(ClaimUsageRow.claim_id)
                    ).scalars()
                ],
                "relations": [
                    {
                        "relation_id": r.relation_id,
                        "from_claim_id": r.from_claim_id,
                        "to_claim_id": r.to_claim_id,
                        "relation_type": r.relation_type,
                        "rationale": r.rationale,
                        "detected_by": r.detected_by,
                        "is_tension": r.is_tension,
                        "tension_kind": r.tension_kind,
                        "tension_status": r.tension_status,
                        "snoozed_until": r.snoozed_until,
                        "created_at": r.created_at,
                    }
                    for r in session.execute(
                        select(RelationRow).order_by(RelationRow.relation_id)
                    ).scalars()
                ],
                "concepts": [
                    {
                        "concept_id": r.concept_id,
                        "canonical_name": r.canonical_name,
                        "aliases_json": r.aliases_json,
                        "external_uri": r.external_uri,
                        "status": r.status,
                    }
                    for r in session.execute(
                        select(ConceptRow).order_by(ConceptRow.concept_id)
                    ).scalars()
                ],
                "claim_concepts": [
                    {"claim_id": r.claim_id, "concept_id": r.concept_id}
                    for r in session.execute(
                        select(ClaimConceptRow).order_by(
                            ClaimConceptRow.claim_id, ClaimConceptRow.concept_id
                        )
                    ).scalars()
                ],
                "concept_relations": [
                    {
                        "from_concept_id": r.from_concept_id,
                        "to_concept_id": r.to_concept_id,
                        "relation_type": r.relation_type,
                        "status": r.status,
                    }
                    for r in session.execute(
                        select(ConceptRelationRow).order_by(
                            ConceptRelationRow.from_concept_id,
                            ConceptRelationRow.to_concept_id,
                            ConceptRelationRow.relation_type,
                        )
                    ).scalars()
                ],
                "digest_items": [
                    {
                        "item_id": r.item_id,
                        "item_type": r.item_type,
                        "ref_id": r.ref_id,
                        "priority_tier": r.priority_tier,
                        "priority_inputs_json": r.priority_inputs_json,
                        "status": r.status,
                        "decision": r.decision,
                        "created_at": r.created_at,
                        "decided_at": r.decided_at,
                    }
                    for r in session.execute(
                        select(DigestItemRow).order_by(DigestItemRow.item_id)
                    ).scalars()
                ],
            }

    # ------------------------------------------------------------------
    # Helpers acteurs & commandes métier
    # ------------------------------------------------------------------

    def _get_actor(self, actor_id: str) -> ActorRow:
        with self.db.session() as session:
            actor = session.get(ActorRow, actor_id)
            if actor is None:
                raise EventStoreError(f"Acteur inconnu : '{actor_id}'.")
            if actor.revoked_at is not None:
                raise OntologyViolationError(f"Clé de l'acteur '{actor_id}' révoquée.")
            return actor

    def register_actor(self, actor: Actor, *, by_actor_id: str | None = None) -> MemoryEvent:
        """Émet `ACTOR_REGISTERED` (permet l'auto-enregistrement au bootstrap)."""
        issuer = by_actor_id or actor.actor_id
        if issuer != actor.actor_id:
            issuer_row = self._get_actor(issuer)
            assert_actor_may_resolve(
                ActorKind(issuer_row.actor_kind),
                bool(issuer_row.may_resolve),
                EventType.ACTOR_REGISTERED.value,
            )
        event = MemoryEvent(
            event_type=EventType.ACTOR_REGISTERED,
            actor_id=issuer,
            payload=actor.model_dump(mode="json"),
            created_at=self._clock(),
        )
        return self.append_event(event)

    def revoke_actor_key(self, target_actor_id: str, *, actor_id: str) -> MemoryEvent:
        """Révoque la clé API d'un acteur (`ACTOR_KEY_REVOKED`, canal humain uniquement)."""
        issuer = self._get_actor(actor_id)
        assert_actor_may_resolve(
            ActorKind(issuer.actor_kind),
            bool(issuer.may_resolve),
            EventType.ACTOR_KEY_REVOKED.value,
        )
        event = MemoryEvent(
            event_type=EventType.ACTOR_KEY_REVOKED,
            actor_id=actor_id,
            payload={"target_actor_id": target_actor_id},
            created_at=self._clock(),
        )
        return self.append_event(event)

    def ingest_source(
        self,
        source: Source,
        segments: list[SourceSegment],
        *,
        actor_id: str,
    ) -> MemoryEvent:
        """Émet `SOURCE_INGESTED` avec la liste complète de `source_segments`."""
        actor = self._get_actor(actor_id)
        if source.actor_id != actor_id:
            raise OntologyViolationError("source.actor_id doit correspondre à l'acteur authentifié.")
        for seg in segments:
            if seg.source_id != source.source_id:
                raise OntologyViolationError("Tous les segments doivent appartenir à source_id.")
            if seg.voice == AuthorVoice.USER and not actor.may_write_user_voice:
                raise OntologyViolationError(
                    f"L'acteur '{actor_id}' ne peut pas produire un segment de voix 'user'."
                )
        payload = source.model_dump(mode="json")
        payload["segments"] = [s.model_dump(mode="json") for s in segments]
        event = MemoryEvent(
            event_type=EventType.SOURCE_INGESTED,
            actor_id=actor_id,
            payload=payload,
            created_at=self._clock(),
        )
        return self.append_event(event)

    def record_source_dependency(
        self, dependency: SourceDependency, *, actor_id: str
    ) -> MemoryEvent:
        """Émet `SOURCE_DEPENDENCY_RECORDED` (reconstructible pour clustering B+)."""
        self._get_actor(actor_id)
        event = MemoryEvent(
            event_type=EventType.SOURCE_DEPENDENCY_RECORDED,
            actor_id=actor_id,
            payload=dependency.model_dump(mode="json"),
            created_at=self._clock(),
        )
        return self.append_event(event)

    def propose_claim(
        self,
        claim: Claim,
        evidence: ClaimEvidence,
        *,
        actor_id: str,
        concept_ids: list[str] | None = None,
    ) -> MemoryEvent:
        """Émet `CLAIM_PROPOSED` après vérification acteur, segment unique et anti-auto-citation."""
        actor = self._get_actor(actor_id)
        with self.db.session() as session:
            src = session.get(SourceRow, evidence.source_id)
            seg = session.get(SourceSegmentRow, evidence.segment_id)
            if src is None or seg is None:
                raise EventStoreError("Source ou segment introuvable pour la preuve primaire.")
            if seg.source_id != src.source_id:
                raise OntologyViolationError("Le segment ne correspond pas à la source.")
            if evidence.claim_id != claim.claim_id:
                raise OntologyViolationError("evidence.claim_id doit correspondre à claim.claim_id.")
            if evidence.char_start < seg.char_start or evidence.char_end > seg.char_end:
                raise OntologyViolationError(
                    "La citation doit être contenue intégralement dans un seul segment L0."
                )

        validate_claim_proposal(
            actor_kind=ActorKind(actor.actor_kind),
            segment_voice=AuthorVoice(seg.voice),
            claim_voice=claim.voice,
            review_state=claim.review_state,
            epistemic_class=claim.epistemic_class,
            trust_tier=src.trust_tier,
        )

        payload = claim.model_dump(mode="json")
        payload["evidence"] = evidence.model_dump(mode="json")
        if concept_ids:
            payload["concept_ids"] = list(dict.fromkeys(concept_ids))
        event = MemoryEvent(
            event_type=EventType.CLAIM_PROPOSED,
            actor_id=actor_id,
            payload=payload,
            created_at=self._clock(),
        )
        return self.append_event(event)

    def verify_evidence(self, evidence: ClaimEvidence, *, actor_id: str) -> MemoryEvent:
        """Émet `EVIDENCE_VERIFIED` (NLI ou preuve additionnelle sur un claim)."""
        self._get_actor(actor_id)
        event = MemoryEvent(
            event_type=EventType.EVIDENCE_VERIFIED,
            actor_id=actor_id,
            payload=evidence.model_dump(mode="json"),
            created_at=self._clock(),
        )
        return self.append_event(event)

    def validate_claim(
        self, claim_id: str, *, actor_id: str, rationale: str | None = None
    ) -> MemoryEvent:
        """Valide un claim (strictement réservé à un canal humain `may_resolve=1`)."""
        actor = self._get_actor(actor_id)
        assert_actor_may_resolve(
            ActorKind(actor.actor_kind), bool(actor.may_resolve), EventType.CLAIM_VALIDATED.value
        )
        event = MemoryEvent(
            event_type=EventType.CLAIM_VALIDATED,
            actor_id=actor_id,
            payload={"claim_id": claim_id, "rationale": rationale},
            created_at=self._clock(),
        )
        return self.append_event(event)

    def reject_claim(
        self,
        claim_id: str,
        rejection_kind: RejectionKind,
        *,
        actor_id: str,
        rationale: str | None = None,
    ) -> MemoryEvent:
        """Rejette un claim (`garbage` ou `refuted` avec justification obligatoire)."""
        actor = self._get_actor(actor_id)
        assert_actor_may_resolve(
            ActorKind(actor.actor_kind), bool(actor.may_resolve), EventType.CLAIM_REJECTED.value
        )
        with self.db.session() as session:
            row = session.get(ClaimRow, claim_id)
            if row is None:
                raise EventStoreError(f"Claim introuvable : {claim_id}")
            validate_review_transition(
                ReviewState(row.review_state),
                ReviewState.REJECTED,
                rejection_kind=rejection_kind,
                refutation_rationale=rationale,
            )
        event = MemoryEvent(
            event_type=EventType.CLAIM_REJECTED,
            actor_id=actor_id,
            payload={
                "claim_id": claim_id,
                "rejection_kind": rejection_kind.value,
                "refutation_rationale": rationale,
            },
            created_at=self._clock(),
        )
        return self.append_event(event)

    def reopen_claim(
        self, claim_id: str, *, actor_id: str, rationale: str | None = None
    ) -> MemoryEvent:
        """Réouvre un claim `refuted` (voie No-Go, §2.4)."""
        actor = self._get_actor(actor_id)
        assert_actor_may_resolve(
            ActorKind(actor.actor_kind), bool(actor.may_resolve), EventType.CLAIM_REOPENED.value
        )
        with self.db.session() as session:
            row = session.get(ClaimRow, claim_id)
            if row is None:
                raise EventStoreError(f"Claim introuvable : {claim_id}")
            target = (
                ReviewState.SELF_AUTHORED
                if row.voice == AuthorVoice.USER.value
                else ReviewState.UNREVIEWED
            )
            validate_claim_reopen(
                ReviewState(row.review_state),
                RejectionKind(row.rejection_kind) if row.rejection_kind else None,
                AuthorVoice(row.voice),
                target,
            )
        event = MemoryEvent(
            event_type=EventType.CLAIM_REOPENED,
            actor_id=actor_id,
            payload={"claim_id": claim_id, "target_state": target.value, "rationale": rationale},
            created_at=self._clock(),
        )
        return self.append_event(event)

    def mark_claim_recheck(
        self, claim_id: str, *, actor_id: str, superseded_by: str | None = None
    ) -> MemoryEvent:
        """Marque `needs_recheck=1` (AGM) sans altérer `review_state` (§2.4)."""
        self._get_actor(actor_id)
        event = MemoryEvent(
            event_type=EventType.CLAIM_MARKED_RECHECK,
            actor_id=actor_id,
            payload={"claim_id": claim_id, "superseded_by": superseded_by},
            created_at=self._clock(),
        )
        return self.append_event(event)

    def clear_claim_recheck(self, claim_id: str, *, actor_id: str) -> MemoryEvent:
        """Lève le drapeau `needs_recheck` après vérification humaine."""
        actor = self._get_actor(actor_id)
        assert_actor_may_resolve(
            ActorKind(actor.actor_kind),
            bool(actor.may_resolve),
            EventType.CLAIM_RECHECK_CLEARED.value,
        )
        event = MemoryEvent(
            event_type=EventType.CLAIM_RECHECK_CLEARED,
            actor_id=actor_id,
            payload={"claim_id": claim_id},
            created_at=self._clock(),
        )
        return self.append_event(event)

    def cite_claim(
        self,
        claim_id: str,
        *,
        actor_id: str,
        assembly_id: str | None = None,
    ) -> MemoryEvent:
        """Émet `CLAIM_CITED` (usage utile réel, incrémente `claim_usage`)."""
        self._get_actor(actor_id)
        event = MemoryEvent(
            event_type=EventType.CLAIM_CITED,
            actor_id=actor_id,
            payload={"claim_id": claim_id, "assembly_id": assembly_id},
            created_at=self._clock(),
        )
        return self.append_event(event)

    def create_relation(self, relation: Relation, *, actor_id: str) -> MemoryEvent:
        """Crée une relation typée L2 ; force une `open_tension` si cible `user` active (`valid_to IS NULL`)."""
        self._get_actor(actor_id)
        if relation.detected_by != actor_id:
            raise OntologyViolationError("relation.detected_by doit correspondre à actor_id.")
        event = MemoryEvent(
            event_type=EventType.RELATION_CREATED,
            actor_id=actor_id,
            payload=relation.model_dump(mode="json"),
            created_at=self._clock(),
        )
        return self.append_event(event)

    def resolve_tension(
        self,
        relation_id: str,
        decision: TensionStatus,
        *,
        actor_id: str,
        rationale: str | None = None,
    ) -> MemoryEvent:
        """Tranche une tension ouverte (canal humain hors MCP) + propagation AGM `needs_recheck`."""
        actor = self._get_actor(actor_id)
        assert_actor_may_resolve(
            ActorKind(actor.actor_kind), bool(actor.may_resolve), EventType.TENSION_RESOLVED.value
        )
        if decision in (TensionStatus.OPEN, TensionStatus.DEFERRED_INVESTIGATE):
            raise OntologyViolationError("resolve_tension exige une décision finale.")
        event = MemoryEvent(
            event_type=EventType.TENSION_RESOLVED,
            actor_id=actor_id,
            payload={
                "relation_id": relation_id,
                "decision": decision.value,
                "rationale": rationale,
            },
            created_at=self._clock(),
        )
        return self.append_event(event)

    def defer_tension(
        self,
        relation_id: str,
        snoozed_until: datetime,
        *,
        actor_id: str,
        rationale: str | None = None,
    ) -> MemoryEvent:
        """Met une tension en sourdine (`deferred_investigate`, `snoozed_until`)."""
        actor = self._get_actor(actor_id)
        assert_actor_may_resolve(
            ActorKind(actor.actor_kind), bool(actor.may_resolve), EventType.TENSION_DEFERRED.value
        )
        event = MemoryEvent(
            event_type=EventType.TENSION_DEFERRED,
            actor_id=actor_id,
            payload={
                "relation_id": relation_id,
                "snoozed_until": format_utc_iso(snoozed_until),
                "rationale": rationale,
            },
            created_at=self._clock(),
        )
        return self.append_event(event)

    def create_box(self, box: Box, *, actor_id: str) -> MemoryEvent:
        """Propose ou crée une Box dynamique."""
        actor = self._get_actor(actor_id)
        if box.status == BoxStatus.ACTIVE:
            assert_actor_may_resolve(
                ActorKind(actor.actor_kind), bool(actor.may_resolve), EventType.BOX_CREATED.value
            )
            etype = EventType.BOX_CREATED
        elif box.status == BoxStatus.PROPOSED:
            etype = EventType.BOX_PROPOSED
        else:
            raise OntologyViolationError(
                f"Statut initial de Box non autorisé à la création : '{box.status.value}'."
            )
        event = MemoryEvent(
            event_type=etype,
            actor_id=actor_id,
            payload=box.model_dump(mode="json"),
            created_at=self._clock(),
        )
        return self.append_event(event)

    def transition_box(
        self, box_id: str, target_status: BoxStatus, *, actor_id: str
    ) -> MemoryEvent:
        """Fait évoluer le statut d'une Box (`active`, `cooled`, `archived`, `purged`)."""
        actor = self._get_actor(actor_id)
        status_to_event = {
            BoxStatus.ACTIVE: EventType.BOX_CREATED,
            BoxStatus.COOLED: EventType.BOX_COOLED,
            BoxStatus.ARCHIVED: EventType.BOX_ARCHIVED,
            BoxStatus.PURGED: EventType.BOX_PURGED,
        }
        etype = status_to_event.get(target_status)
        if etype is None:
            raise OntologyViolationError(f"Transition vers '{target_status.value}' non supportée.")
        if target_status in (BoxStatus.ACTIVE, BoxStatus.PURGED):
            assert_actor_may_resolve(
                ActorKind(actor.actor_kind), bool(actor.may_resolve), etype.value
            )
        event = MemoryEvent(
            event_type=etype,
            actor_id=actor_id,
            payload={"box_id": box_id, "target_status": target_status.value},
            created_at=self._clock(),
        )
        return self.append_event(event)

    def bind_box(self, binding: BoxBinding, *, actor_id: str) -> MemoryEvent:
        """Associe un dépôt Git / thread Telegram / défaut CLI à une Box (`BOX_BOUND`)."""
        actor = self._get_actor(actor_id)
        assert_actor_may_resolve(
            ActorKind(actor.actor_kind), bool(actor.may_resolve), EventType.BOX_BOUND.value
        )
        event = MemoryEvent(
            event_type=EventType.BOX_BOUND,
            actor_id=actor_id,
            payload=binding.model_dump(mode="json"),
            created_at=self._clock(),
        )
        return self.append_event(event)

    def promote_claim_global(self, claim_id: str, *, actor_id: str) -> MemoryEvent:
        """Promeut un claim vers `global_transversal` (Bigger Picture)."""
        actor = self._get_actor(actor_id)
        assert_actor_may_resolve(
            ActorKind(actor.actor_kind),
            bool(actor.may_resolve),
            EventType.CLAIM_PROMOTED_GLOBAL.value,
        )
        event = MemoryEvent(
            event_type=EventType.CLAIM_PROMOTED_GLOBAL,
            actor_id=actor_id,
            payload={"claim_id": claim_id},
            created_at=self._clock(),
        )
        return self.append_event(event)

    def propose_concept(
        self,
        concept: Concept,
        *,
        actor_id: str,
        claim_ids: list[str] | None = None,
    ) -> MemoryEvent:
        actor = self._get_actor(actor_id)
        if concept.status == ConceptStatus.VALIDATED:
            assert_actor_may_resolve(
                ActorKind(actor.actor_kind),
                bool(actor.may_resolve),
                EventType.CONCEPT_VALIDATED.value,
            )
        payload = concept.model_dump(mode="json")
        if claim_ids:
            payload["claim_ids"] = list(dict.fromkeys(claim_ids))
        event = MemoryEvent(
            event_type=EventType.CONCEPT_PROPOSED,
            actor_id=actor_id,
            payload=payload,
            created_at=self._clock(),
        )
        return self.append_event(event)

    def validate_concept(self, concept_id: str, *, actor_id: str) -> MemoryEvent:
        actor = self._get_actor(actor_id)
        assert_actor_may_resolve(
            ActorKind(actor.actor_kind), bool(actor.may_resolve), EventType.CONCEPT_VALIDATED.value
        )
        event = MemoryEvent(
            event_type=EventType.CONCEPT_VALIDATED,
            actor_id=actor_id,
            payload={"concept_id": concept_id},
            created_at=self._clock(),
        )
        return self.append_event(event)

    def merge_concepts(
        self, source_concept_id: str, target_concept_id: str, *, actor_id: str
    ) -> MemoryEvent:
        actor = self._get_actor(actor_id)
        assert_actor_may_resolve(
            ActorKind(actor.actor_kind), bool(actor.may_resolve), EventType.CONCEPT_MERGED.value
        )
        if source_concept_id == target_concept_id:
            raise OntologyViolationError("Impossible de fusionner un concept avec lui-même.")
        event = MemoryEvent(
            event_type=EventType.CONCEPT_MERGED,
            actor_id=actor_id,
            payload={
                "source_concept_id": source_concept_id,
                "target_concept_id": target_concept_id,
            },
            created_at=self._clock(),
        )
        return self.append_event(event)

    def propose_concept_relation(
        self, relation: ConceptRelation, *, actor_id: str
    ) -> MemoryEvent:
        self._get_actor(actor_id)
        event = MemoryEvent(
            event_type=EventType.CONCEPT_RELATION_PROPOSED,
            actor_id=actor_id,
            payload=relation.model_dump(mode="json"),
            created_at=self._clock(),
        )
        return self.append_event(event)

    def validate_concept_relation(
        self,
        from_concept_id: str,
        to_concept_id: str,
        relation_type: str,
        *,
        actor_id: str,
    ) -> MemoryEvent:
        actor = self._get_actor(actor_id)
        assert_actor_may_resolve(
            ActorKind(actor.actor_kind),
            bool(actor.may_resolve),
            EventType.CONCEPT_RELATION_VALIDATED.value,
        )
        event = MemoryEvent(
            event_type=EventType.CONCEPT_RELATION_VALIDATED,
            actor_id=actor_id,
            payload={
                "from_concept_id": from_concept_id,
                "to_concept_id": to_concept_id,
                "relation_type": relation_type,
            },
            created_at=self._clock(),
        )
        return self.append_event(event)

    # ------------------------------------------------------------------
    # Télémétrie opérationnelle (hors memory_events) & escalade unique
    # ------------------------------------------------------------------

    def record_exposure(
        self,
        claim_ids: list[str],
        *,
        system_actor_id: str = "sleep_worker",
        escalation_threshold: int = 5,
    ) -> list[MemoryEvent]:
        """Met à jour `exposure_telemetry` hors `memory_events` et émet `DIGEST_ESCALATED` 1 fois."""
        if not claim_ids:
            return []
        self._get_actor(system_actor_id)
        now_iso = self._now_iso()
        to_escalate: list[str] = []

        with self.db.session(immediate=True) as session:
            for cid in dict.fromkeys(claim_ids):
                claim = session.get(ClaimRow, cid)
                if claim is None:
                    continue
                row = session.get(ExposureTelemetryRow, cid)
                if row is None:
                    row = ExposureTelemetryRow(
                        claim_id=cid,
                        exposed_count=1,
                        exposed_since_last_decision=1,
                        last_exposed_at=now_iso,
                        escalated_at=None,
                    )
                    session.add(row)
                else:
                    row.exposed_count += 1
                    row.exposed_since_last_decision += 1
                    row.last_exposed_at = now_iso

                if (
                    claim.review_state == ReviewState.UNREVIEWED.value
                    and row.exposed_since_last_decision >= escalation_threshold
                    and row.escalated_at is None
                ):
                    row.escalated_at = now_iso
                    to_escalate.append(cid)

        escalated_events: list[MemoryEvent] = []
        for cid in to_escalate:
            ev = MemoryEvent(
                event_type=EventType.DIGEST_ESCALATED,
                actor_id=system_actor_id,
                payload={
                    "claim_id": cid,
                    "threshold": escalation_threshold,
                    "item_id": f"esc_{cid}",
                },
                created_at=self._clock(),
            )
            escalated_events.append(self.append_event(ev))
        return escalated_events

    def create_digest_item(self, item: DigestItem, *, actor_id: str) -> MemoryEvent:
        """Émet `DIGEST_ITEM_CREATED` pour pousser un claim, une tension ou une proposition au digest."""
        self._get_actor(actor_id)
        event = MemoryEvent(
            event_type=EventType.DIGEST_ITEM_CREATED,
            actor_id=actor_id,
            payload=item.model_dump(mode="json"),
            created_at=self._clock(),
        )
        return self.append_event(event)

    def decide_digest_item(
        self,
        item_id: str,
        *,
        decision: str,
        actor_id: str,
    ) -> MemoryEvent:
        """Tranche un item de la file du digest (`DIGEST_ITEM_DECIDED`, canal humain uniquement)."""
        actor = self._get_actor(actor_id)
        assert_actor_may_resolve(
            ActorKind(actor.actor_kind), bool(actor.may_resolve), EventType.DIGEST_ITEM_DECIDED.value
        )
        event = MemoryEvent(
            event_type=EventType.DIGEST_ITEM_DECIDED,
            actor_id=actor_id,
            payload={"item_id": item_id, "decision": decision},
            created_at=self._clock(),
        )
        return self.append_event(event)

    # ------------------------------------------------------------------
    # Projecteur 100 % déterministe (aucun appel à now()/utc_now())
    # ------------------------------------------------------------------

    def _apply_event_to_projection(self, session: Session, event: MemoryEvent) -> None:
        p = event.payload
        etype = event.event_type
        ev_ts = format_utc_iso(event.created_at)

        if etype == EventType.ACTOR_REGISTERED:
            existing = session.get(ActorRow, p["actor_id"])
            if existing is None:
                session.add(
                    ActorRow(
                        actor_id=p["actor_id"],
                        actor_kind=p["actor_kind"],
                        may_write_user_voice=1 if p.get("may_write_user_voice") else 0,
                        may_resolve=1 if p.get("may_resolve") else 0,
                        api_key_hash=p.get("api_key_hash"),
                        revoked_at=p.get("revoked_at"),
                        created_at=p.get("created_at", ev_ts),
                    )
                )
        elif etype == EventType.ACTOR_KEY_REVOKED:
            actor = session.get(ActorRow, p["target_actor_id"])
            if actor is None:
                raise EventStoreError(f"Acteur introuvable : {p['target_actor_id']}")
            actor.revoked_at = ev_ts
            actor.api_key_hash = None
        elif etype == EventType.SOURCE_INGESTED:
            session.add(
                SourceRow(
                    source_id=p["source_id"],
                    file_path=p["file_path"],
                    attachment_path=p.get("attachment_path"),
                    sha256_hash=p["sha256_hash"],
                    source_type=p["source_type"],
                    source_origin=p["source_origin"],
                    capture_channel=p["capture_channel"],
                    actor_id=p["actor_id"],
                    box_id=p.get("box_id"),
                    sensitivity_level=p.get("sensitivity_level", "normal"),
                    trust_tier=p["trust_tier"],
                    extraction_policy=p.get("extraction_policy", "own_segments"),
                    captured_at=p.get("captured_at", ev_ts),
                )
            )
            session.flush()
            for seg in p.get("segments", []):
                session.add(
                    SourceSegmentRow(
                        segment_id=seg["segment_id"],
                        source_id=p["source_id"],
                        seg_index=seg["seg_index"],
                        char_start=seg["char_start"],
                        char_end=seg["char_end"],
                        speaker=seg["speaker"],
                        origin_kind=seg["origin_kind"],
                        voice=seg["voice"],
                        parser_version=seg.get("parser_version", "v1"),
                    )
                )
        elif etype == EventType.SOURCE_DEPENDENCY_RECORDED:
            session.add(
                SourceDependencyRow(
                    dep_id=p["dep_id"],
                    from_source_id=p["from_source_id"],
                    to_source_id=p["to_source_id"],
                    dependency_type=p["dependency_type"],
                    p_dep=p["p_dep"],
                    signals_json=json.dumps(p.get("signals", {}), ensure_ascii=False, sort_keys=True),
                    detector_version=p.get("detector_version", "v1"),
                    created_at=p.get("created_at", ev_ts),
                )
            )
        elif etype == EventType.CLAIM_PROPOSED:
            session.add(
                ClaimRow(
                    claim_id=p["claim_id"],
                    claim_text=p["claim_text"],
                    claim_type=p["claim_type"],
                    user_stance=p.get("user_stance"),
                    epistemic_mode=p.get("epistemic_mode", "asserted"),
                    attribution=p.get("attribution"),
                    qualifier=p.get("qualifier"),
                    voice=p["voice"],
                    proposed_by=p["proposed_by"],
                    author_ref=p["author_ref"],
                    box_id=p.get("box_id"),
                    scope=p.get("scope", ClaimScope.BOX_LOCAL.value),
                    domain_sensitivity=p.get("domain_sensitivity", "normal"),
                    volatility_override=p.get("volatility_override"),
                    review_state=p["review_state"],
                    rejection_kind=p.get("rejection_kind"),
                    refutation_rationale=p.get("refutation_rationale"),
                    epistemic_class=p.get("epistemic_class", "standard"),
                    needs_recheck=1 if p.get("needs_recheck") else 0,
                    expired_unreviewed=1 if p.get("expired_unreviewed") else 0,
                    derived_by_model=p.get("derived_by_model"),
                    derived_by_prompt=p.get("derived_by_prompt"),
                    derived_by_version=p.get("derived_by_version"),
                    valid_from=p.get("valid_from"),
                    valid_to=p.get("valid_to"),
                    learned_at=p.get("learned_at", ev_ts),
                )
            )
            session.flush()
            ev_data = p["evidence"]
            session.add(
                ClaimEvidenceRow(
                    evidence_id=ev_data["evidence_id"],
                    claim_id=p["claim_id"],
                    source_id=ev_data["source_id"],
                    segment_id=ev_data["segment_id"],
                    quote=ev_data["quote"],
                    char_start=ev_data["char_start"],
                    char_end=ev_data["char_end"],
                    is_primary=1 if ev_data.get("is_primary", True) else 0,
                    source_origin=ev_data["source_origin"],
                    nli_verdict=ev_data.get("nli_verdict"),
                    nli_model_id=ev_data.get("nli_model_id"),
                    verified_at=ev_data.get("verified_at", ev_ts),
                )
            )
            session.add(ClaimUsageRow(claim_id=p["claim_id"], cited_count=0, last_cited_at=None))
            for concept_id in p.get("concept_ids", []):
                session.add(ClaimConceptRow(claim_id=p["claim_id"], concept_id=concept_id))
        elif etype == EventType.EVIDENCE_VERIFIED:
            existing_ev = session.get(ClaimEvidenceRow, p["evidence_id"])
            if existing_ev is not None:
                existing_ev.nli_verdict = p.get("nli_verdict")
                existing_ev.nli_model_id = p.get("nli_model_id")
                existing_ev.verified_at = p.get("verified_at", ev_ts)
            else:
                session.add(
                    ClaimEvidenceRow(
                        evidence_id=p["evidence_id"],
                        claim_id=p["claim_id"],
                        source_id=p["source_id"],
                        segment_id=p["segment_id"],
                        quote=p["quote"],
                        char_start=p["char_start"],
                        char_end=p["char_end"],
                        is_primary=1 if p.get("is_primary", False) else 0,
                        source_origin=p["source_origin"],
                        nli_verdict=p.get("nli_verdict"),
                        nli_model_id=p.get("nli_model_id"),
                        verified_at=p.get("verified_at", ev_ts),
                    )
                )
        elif etype == EventType.CLAIM_VALIDATED:
            claim = session.get(ClaimRow, p["claim_id"])
            if claim is None:
                raise EventStoreError(f"Claim introuvable : {p['claim_id']}")
            validate_review_transition(ReviewState(claim.review_state), ReviewState.VALIDATED)
            claim.review_state = ReviewState.VALIDATED.value
        elif etype == EventType.CLAIM_REJECTED:
            claim = session.get(ClaimRow, p["claim_id"])
            if claim is None:
                raise EventStoreError(f"Claim introuvable : {p['claim_id']}")
            kind = RejectionKind(p["rejection_kind"])
            rationale = p.get("refutation_rationale")
            validate_review_transition(
                ReviewState(claim.review_state),
                ReviewState.REJECTED,
                rejection_kind=kind,
                refutation_rationale=rationale,
            )
            claim.review_state = ReviewState.REJECTED.value
            claim.rejection_kind = kind.value
            claim.refutation_rationale = rationale
        elif etype == EventType.CLAIM_REOPENED:
            claim = session.get(ClaimRow, p["claim_id"])
            if claim is None:
                raise EventStoreError(f"Claim introuvable : {p['claim_id']}")
            target = ReviewState(p["target_state"])
            validate_claim_reopen(
                ReviewState(claim.review_state),
                RejectionKind(claim.rejection_kind) if claim.rejection_kind else None,
                AuthorVoice(claim.voice),
                target,
            )
            claim.review_state = target.value
            claim.rejection_kind = None
            claim.refutation_rationale = None
        elif etype == EventType.CLAIM_MARKED_RECHECK:
            claim = session.get(ClaimRow, p["claim_id"])
            if claim is not None:
                claim.needs_recheck = 1
        elif etype == EventType.CLAIM_RECHECK_CLEARED:
            claim = session.get(ClaimRow, p["claim_id"])
            if claim is not None:
                claim.needs_recheck = 0
        elif etype == EventType.CLAIM_EXPIRED_UNREVIEWED:
            claim = session.get(ClaimRow, p["claim_id"])
            if claim is None:
                raise EventStoreError(f"Claim introuvable : {p['claim_id']}")
            claim.expired_unreviewed = 1
        elif etype == EventType.CLAIM_PROMOTED_GLOBAL:
            claim = session.get(ClaimRow, p["claim_id"])
            if claim is None:
                raise EventStoreError(f"Claim introuvable : {p['claim_id']}")
            claim.scope = ClaimScope.GLOBAL_TRANSVERSAL.value
        elif etype == EventType.CLAIM_CITED:
            usage = session.get(ClaimUsageRow, p["claim_id"])
            if usage is None:
                raise EventStoreError(f"ClaimUsage introuvable : {p['claim_id']}")
            usage.cited_count += 1
            usage.last_cited_at = ev_ts
        elif etype == EventType.DIGEST_ESCALATED:
            item_id = p.get("item_id", f"esc_{p['claim_id']}")
            if session.get(DigestItemRow, item_id) is None:
                session.add(
                    DigestItemRow(
                        item_id=item_id,
                        item_type="claim_review",
                        ref_id=p["claim_id"],
                        priority_tier=2,
                        priority_inputs_json=json.dumps(
                            {"escalated": True, "threshold": p.get("threshold")},
                            sort_keys=True,
                        ),
                        status="pending",
                        decision=None,
                        created_at=ev_ts,
                        decided_at=None,
                    )
                )
        elif etype == EventType.RELATION_CREATED:
            from_c = session.get(ClaimRow, p["from_claim_id"])
            to_c = session.get(ClaimRow, p["to_claim_id"])
            if from_c is None or to_c is None:
                raise EventStoreError("Claim source ou cible introuvable pour RELATION_CREATED.")

            is_tension = bool(p.get("is_tension", False))
            tension_status = p.get("tension_status")
            # §2.7 & §5.4 : contradiction sur position utilisateur ACTUELLE (`valid_to IS NULL`) => open_tension
            if (
                p["relation_type"] == RelationType.CONTRADICTS.value
                and (
                    (from_c.voice == AuthorVoice.USER.value and from_c.valid_to is None)
                    or (to_c.voice == AuthorVoice.USER.value and to_c.valid_to is None)
                )
            ):
                is_tension = True
                if tension_status is None:
                    tension_status = TensionStatus.OPEN.value

            session.add(
                RelationRow(
                    relation_id=p["relation_id"],
                    from_claim_id=p["from_claim_id"],
                    to_claim_id=p["to_claim_id"],
                    relation_type=p["relation_type"],
                    rationale=p["rationale"],
                    detected_by=p["detected_by"],
                    is_tension=1 if is_tension else 0,
                    tension_kind=p.get("tension_kind"),
                    tension_status=tension_status,
                    snoozed_until=p.get("snoozed_until"),
                    created_at=p.get("created_at", ev_ts),
                )
            )
        elif etype == EventType.TENSION_RESOLVED:
            rel = session.get(RelationRow, p["relation_id"])
            if rel is None or rel.is_tension == 0 or rel.tension_status is None:
                raise EventStoreError(f"Tension introuvable : {p['relation_id']}")
            decision = TensionStatus(p["decision"])
            validate_tension_transition(TensionStatus(rel.tension_status), decision)
            rel.tension_status = decision.value
            rel.snoozed_until = None
        elif etype == EventType.TENSION_DEFERRED:
            rel = session.get(RelationRow, p["relation_id"])
            if rel is None or rel.is_tension == 0 or rel.tension_status is None:
                raise EventStoreError(f"Tension introuvable : {p['relation_id']}")
            validate_tension_transition(
                TensionStatus(rel.tension_status), TensionStatus.DEFERRED_INVESTIGATE
            )
            rel.tension_status = TensionStatus.DEFERRED_INVESTIGATE.value
            rel.snoozed_until = p["snoozed_until"]
        elif etype in (EventType.BOX_PROPOSED, EventType.BOX_CREATED):
            existing_box = session.get(BoxRow, p["box_id"])
            if existing_box is not None and etype == EventType.BOX_CREATED:
                validate_box_transition(BoxStatus(existing_box.status), BoxStatus.ACTIVE)
                existing_box.status = BoxStatus.ACTIVE.value
            else:
                session.add(
                    BoxRow(
                        box_id=p["box_id"],
                        slug=p["slug"],
                        display_name=p["display_name"],
                        status=p["status"],
                        is_sensitive=1 if p.get("is_sensitive") else 0,
                        db_path=p.get("db_path"),
                        volatility_tier=p.get("volatility_tier", "slow_moving"),
                        created_at=p.get("created_at", ev_ts),
                    )
                )
        elif etype in (EventType.BOX_COOLED, EventType.BOX_ARCHIVED, EventType.BOX_PURGED):
            box = session.get(BoxRow, p["box_id"])
            if box is None:
                raise EventStoreError(f"Box introuvable : {p['box_id']}")
            target = BoxStatus(p["target_status"])
            validate_box_transition(BoxStatus(box.status), target)
            box.status = target.value
        elif etype == EventType.BOX_BOUND:
            session.add(
                BoxBindingRow(
                    binding_id=p["binding_id"],
                    box_id=p["box_id"],
                    binding_type=p["binding_type"],
                    binding_value=p["binding_value"],
                )
            )
        elif etype == EventType.CONCEPT_PROPOSED:
            session.add(
                ConceptRow(
                    concept_id=p["concept_id"],
                    canonical_name=p["canonical_name"],
                    aliases_json=json.dumps(p.get("aliases", []), ensure_ascii=False),
                    external_uri=p.get("external_uri"),
                    status=p["status"],
                )
            )
            session.flush()
            for claim_id in p.get("claim_ids", []):
                session.add(ClaimConceptRow(claim_id=claim_id, concept_id=p["concept_id"]))
        elif etype == EventType.CONCEPT_VALIDATED:
            concept = session.get(ConceptRow, p["concept_id"])
            if concept is None:
                raise EventStoreError(f"Concept introuvable : {p['concept_id']}")
            concept.status = ConceptStatus.VALIDATED.value
        elif etype == EventType.CONCEPT_MERGED:
            src = session.get(ConceptRow, p["source_concept_id"])
            dst = session.get(ConceptRow, p["target_concept_id"])
            if src is None or dst is None:
                raise EventStoreError("Concept source ou cible introuvable pour CONCEPT_MERGED.")
            dst_aliases = list(json.loads(dst.aliases_json))
            src_aliases = list(json.loads(src.aliases_json))
            for candidate in [src.canonical_name, *src_aliases]:
                if candidate != dst.canonical_name and candidate not in dst_aliases:
                    dst_aliases.append(candidate)
            dst.aliases_json = json.dumps(dst_aliases, ensure_ascii=False)

            src_links = session.execute(
                select(ClaimConceptRow).where(ClaimConceptRow.concept_id == src.concept_id)
            ).scalars().all()
            existing_dst = set(
                session.execute(
                    select(ClaimConceptRow.claim_id).where(
                        ClaimConceptRow.concept_id == dst.concept_id
                    )
                ).scalars().all()
            )
            for link in src_links:
                if link.claim_id not in existing_dst:
                    session.add(ClaimConceptRow(claim_id=link.claim_id, concept_id=dst.concept_id))
                session.delete(link)

            src_learning = session.get(LearningStateRow, src.concept_id)
            if src_learning is not None:
                session.delete(src_learning)
            session.flush()
            session.delete(src)
        elif etype == EventType.CONCEPT_RELATION_PROPOSED:
            session.add(
                ConceptRelationRow(
                    from_concept_id=p["from_concept_id"],
                    to_concept_id=p["to_concept_id"],
                    relation_type=p["relation_type"],
                    status=p["status"],
                )
            )
        elif etype == EventType.CONCEPT_RELATION_VALIDATED:
            crel = session.get(
                ConceptRelationRow,
                (p["from_concept_id"], p["to_concept_id"], p["relation_type"]),
            )
            if crel is None:
                raise EventStoreError("Relation de concept introuvable.")
            crel.status = ConceptStatus.VALIDATED.value
        elif etype == EventType.DIGEST_ITEM_CREATED:
            if session.get(DigestItemRow, p["item_id"]) is None:
                session.add(
                    DigestItemRow(
                        item_id=p["item_id"],
                        item_type=p["item_type"],
                        ref_id=p["ref_id"],
                        priority_tier=p["priority_tier"],
                        priority_inputs_json=json.dumps(
                            p.get("priority_inputs", {}), ensure_ascii=False, sort_keys=True
                        ),
                        status=p.get("status", DigestItemStatus.PENDING.value),
                        decision=p.get("decision"),
                        created_at=p.get("created_at", ev_ts),
                        decided_at=p.get("decided_at"),
                    )
                )
        elif etype == EventType.DIGEST_ITEM_DECIDED:
            drow = session.get(DigestItemRow, p["item_id"])
            if drow is None:
                raise EventStoreError(f"DigestItem introuvable : {p['item_id']}")
            drow.status = DigestItemStatus.DECIDED.value
            drow.decision = p.get("decision")
            drow.decided_at = ev_ts
        elif etype == EventType.DIGEST_ITEM_EXPIRED:
            drow = session.get(DigestItemRow, p["item_id"])
            if drow is not None:
                drow.status = DigestItemStatus.EXPIRED.value
                drow.decided_at = ev_ts
        elif etype in (
            EventType.SECRET_REDACTED,
            EventType.SOURCE_RELIABILITY_UPDATED,
            EventType.SOURCE_RETRACTED,
            EventType.SOURCE_PURGED,
            EventType.LEARNING_ATTEMPT_RECORDED,
        ):
            # Événements gérés par les jalons suivants ou audit append-only
            pass
        else:
            raise EventStoreError(f"Type d'événement non pris en charge : {etype}")
