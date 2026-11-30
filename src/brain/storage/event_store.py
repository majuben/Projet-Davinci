"""Event Store append-only (`memory_events`) + projections transactionnelles SQLite + replay."""

import json
from pathlib import Path
from typing import Any

from sqlalchemy import delete, literal_column, select
from sqlalchemy.orm import Session

from brain.domain.models import (
    Box,
    Claim,
    Concept,
    MemoryEvent,
    Relation,
    Source,
    system_now,
)
from brain.domain.ontology import (
    AuthorVoice,
    BoxStatus,
    ClaimScope,
    ConceptStatus,
    EventType,
    OntologyViolationError,
    RelationType,
    ReviewStatus,
    TensionStatus,
    assert_human_actor,
    validate_actor_claim_proposal,
    validate_box_transition,
    validate_review_transition,
    validate_tension_transition,
)
from brain.storage.database import (
    BoxRow,
    ClaimConceptRow,
    ClaimRow,
    ConceptRow,
    DatabaseManager,
    LearningStateRow,
    MemoryEventRow,
    RelationRow,
    SourceRow,
)


class EventStoreError(RuntimeError):
    """Erreur levée lors de l'écriture ou du replay d'un événement."""


class EventStore:
    """Moteur Event Sourcing : append-only `memory_events` + projections SQLite ACID."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    # ------------------------------------------------------------------
    # Primitives append / replay / backup JSONL
    # ------------------------------------------------------------------

    def append_event(self, event: MemoryEvent) -> MemoryEvent:
        """Enregistre l'événement dans `memory_events` et met à jour les projections en 1 transaction."""
        with self.db.session() as session:
            self._append_in_session(session, event)
        return event

    def _append_in_session(self, session: Session, event: MemoryEvent) -> None:
        row = MemoryEventRow(
            event_id=event.event_id,
            event_type=event.event_type.value,
            actor_id=event.actor_id,
            payload_json=json.dumps(event.payload, ensure_ascii=False, sort_keys=True),
            created_at=event.created_at.isoformat(),
        )
        session.add(row)
        self._apply_event_to_projection(session, event)

    def list_events(self) -> list[MemoryEvent]:
        """Retourne tous les événements du journal dans leur ordre strict d'insertion."""
        with self.db.session() as session:
            rows = session.execute(
                select(MemoryEventRow).order_by(literal_column("rowid").asc())
            ).scalars().all()
            return [
                MemoryEvent(
                    event_id=row.event_id,
                    event_type=EventType(row.event_type),
                    actor_id=row.actor_id,
                    payload=json.loads(row.payload_json),
                    created_at=row.created_at,
                )
                for row in rows
            ]

    def rebuild_projections(self) -> int:
        """Efface toutes les tables de projection et rejoue `memory_events` depuis zéro."""
        with self.db.session() as session:
            # Suppression dans l'ordre inverse des clés étrangères
            session.execute(delete(ClaimConceptRow))
            session.execute(delete(LearningStateRow))
            session.execute(delete(RelationRow))
            session.execute(delete(ClaimRow))
            session.execute(delete(SourceRow))
            session.execute(delete(ConceptRow))
            session.execute(delete(BoxRow))
            session.flush()

            rows = session.execute(
                select(MemoryEventRow).order_by(literal_column("rowid").asc())
            ).scalars().all()

            for row in rows:
                event = MemoryEvent(
                    event_id=row.event_id,
                    event_type=EventType(row.event_type),
                    actor_id=row.actor_id,
                    payload=json.loads(row.payload_json),
                    created_at=row.created_at,
                )
                self._apply_event_to_projection(session, event)

            return len(rows)

    def export_events_jsonl(self, output_path: Path, since_event_id: str | None = None) -> int:
        """Exporte le journal `memory_events` (ou un delta après `since_event_id`) en JSONL."""
        events = self.list_events()
        if since_event_id is not None:
            idx = next(
                (i for i, ev in enumerate(events) if ev.event_id == since_event_id),
                None,
            )
            if idx is None:
                raise EventStoreError(f"Événement de référence introuvable : {since_event_id}")
            events = events[idx + 1 :]

        output_path.parent.mkdir(parents=True, exist_ok=True)
        with output_path.open("w", encoding="utf-8") as handle:
            for ev in events:
                line = {
                    "event_id": ev.event_id,
                    "event_type": ev.event_type.value,
                    "actor_id": ev.actor_id,
                    "payload": ev.payload,
                    "created_at": ev.created_at.isoformat(),
                }
                handle.write(json.dumps(line, ensure_ascii=False, sort_keys=True) + "\n")
        return len(events)

    def import_events_jsonl(self, input_path: Path, *, rebuild: bool = True) -> int:
        """Importe des événements depuis un export JSONL et reconstruit optionnellement les projections."""
        if not input_path.exists():
            raise EventStoreError(f"Fichier JSONL introuvable : {input_path}")

        imported = 0
        with self.db.session() as session:
            existing_ids = set(session.execute(select(MemoryEventRow.event_id)).scalars().all())
            with input_path.open("r", encoding="utf-8") as handle:
                for raw_line in handle:
                    stripped = raw_line.strip()
                    if not stripped:
                        continue
                    data = json.loads(stripped)
                    event = MemoryEvent(**data)
                    if event.event_id in existing_ids:
                        continue
                    session.add(
                        MemoryEventRow(
                            event_id=event.event_id,
                            event_type=event.event_type.value,
                            actor_id=event.actor_id,
                            payload_json=json.dumps(
                                event.payload, ensure_ascii=False, sort_keys=True
                            ),
                            created_at=event.created_at.isoformat(),
                        )
                    )
                    existing_ids.add(event.event_id)
                    imported += 1

        if rebuild and imported > 0:
            self.rebuild_projections()
        return imported

    def snapshot_state(self) -> dict[str, list[dict[str, Any]]]:
        """Retourne un instantané déterministe des tables de projection (utile pour vérifier un replay)."""
        with self.db.session() as session:
            return {
                "boxes": [
                    {
                        "box_id": r.box_id,
                        "slug": r.slug,
                        "display_name": r.display_name,
                        "status": r.status,
                        "created_at": r.created_at,
                    }
                    for r in session.execute(select(BoxRow).order_by(BoxRow.box_id)).scalars()
                ],
                "sources": [
                    {
                        "source_id": r.source_id,
                        "file_path": r.file_path,
                        "sha256_hash": r.sha256_hash,
                        "source_type": r.source_type,
                        "author_voice": r.author_voice,
                        "box_id": r.box_id,
                        "trust_tier": r.trust_tier,
                        "captured_at": r.captured_at,
                    }
                    for r in session.execute(select(SourceRow).order_by(SourceRow.source_id)).scalars()
                ],
                "claims": [
                    {
                        "claim_id": r.claim_id,
                        "claim_text": r.claim_text,
                        "claim_type": r.claim_type,
                        "voice": r.voice,
                        "author_id": r.author_id,
                        "source_id": r.source_id,
                        "evidence_quote": r.evidence_quote,
                        "evidence_char_start": r.evidence_char_start,
                        "evidence_char_end": r.evidence_char_end,
                        "box_id": r.box_id,
                        "scope": r.scope,
                        "domain_sensitivity": r.domain_sensitivity,
                        "review_status": r.review_status,
                        "valid_from": r.valid_from,
                        "valid_to": r.valid_to,
                        "learned_at": r.learned_at,
                        "access_count": r.access_count,
                        "last_accessed_at": r.last_accessed_at,
                    }
                    for r in session.execute(select(ClaimRow).order_by(ClaimRow.claim_id)).scalars()
                ],
                "relations": [
                    {
                        "relation_id": r.relation_id,
                        "from_claim_id": r.from_claim_id,
                        "to_claim_id": r.to_claim_id,
                        "relation_type": r.relation_type,
                        "rationale": r.rationale,
                        "is_tension": r.is_tension,
                        "tension_status": r.tension_status,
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
            }

    # ------------------------------------------------------------------
    # Commandes métier (validées par ontology.py)
    # ------------------------------------------------------------------

    def ingest_source(self, source: Source, actor_id: str = "user") -> MemoryEvent:
        """Émet `SOURCE_INGESTED` après vérification de cohérence voix/acteur."""
        if source.author_voice == AuthorVoice.USER and actor_id != "user":
            raise OntologyViolationError(
                f"L'acteur '{actor_id}' ne peut pas ingérer une source avec author_voice='user'."
            )
        event = MemoryEvent(
            event_type=EventType.SOURCE_INGESTED,
            actor_id=actor_id,
            payload=source.model_dump(mode="json"),
        )
        return self.append_event(event)

    def propose_claim(
        self,
        claim: Claim,
        actor_id: str,
        concept_ids: list[str] | None = None,
    ) -> MemoryEvent:
        """Émet `CLAIM_PROPOSED` en appliquant la séparation des voix et l'autorité acteur."""
        validate_actor_claim_proposal(actor_id, claim.voice, claim.review_status)
        payload = claim.model_dump(mode="json")
        if concept_ids:
            payload["concept_ids"] = list(dict.fromkeys(concept_ids))
        event = MemoryEvent(
            event_type=EventType.CLAIM_PROPOSED,
            actor_id=actor_id,
            payload=payload,
        )
        return self.append_event(event)

    def validate_claim(
        self,
        claim_id: str,
        actor_id: str = "user",
        rationale: str | None = None,
    ) -> MemoryEvent:
        """Valide un claim (strictement réservé à l'humain)."""
        assert_human_actor(actor_id, EventType.CLAIM_VALIDATED.value)
        event = MemoryEvent(
            event_type=EventType.CLAIM_VALIDATED,
            actor_id=actor_id,
            payload={"claim_id": claim_id, "rationale": rationale},
        )
        return self.append_event(event)

    def reject_claim(
        self,
        claim_id: str,
        actor_id: str = "user",
        rationale: str | None = None,
    ) -> MemoryEvent:
        """Rejette un claim (strictement réservé à l'humain)."""
        assert_human_actor(actor_id, EventType.CLAIM_REJECTED.value)
        event = MemoryEvent(
            event_type=EventType.CLAIM_REJECTED,
            actor_id=actor_id,
            payload={"claim_id": claim_id, "rationale": rationale},
        )
        return self.append_event(event)

    def expire_claim(self, claim_id: str, actor_id: str = "sleep_worker") -> MemoryEvent:
        """Passe un claim non revu excédant le plafond du digest en `expired_unreviewed`."""
        event = MemoryEvent(
            event_type=EventType.CLAIM_EXPIRED,
            actor_id=actor_id,
            payload={"claim_id": claim_id},
        )
        return self.append_event(event)

    def create_relation(
        self, relation: Relation, actor_id: str = "sleep_worker"
    ) -> MemoryEvent:
        """Crée une arête typée (et éventuellement une `open_tension`) entre deux claims."""
        event = MemoryEvent(
            event_type=EventType.RELATION_CREATED,
            actor_id=actor_id,
            payload=relation.model_dump(mode="json"),
        )
        return self.append_event(event)

    def resolve_tension(
        self,
        relation_id: str,
        decision: TensionStatus,
        actor_id: str = "user",
        rationale: str | None = None,
    ) -> MemoryEvent:
        """Tranche une tension ouverte (strictement réservé à l'humain)."""
        assert_human_actor(actor_id, EventType.TENSION_RESOLVED.value)
        if decision == TensionStatus.OPEN:
            raise OntologyViolationError("Une décision de résolution ne peut pas être 'open'.")
        event = MemoryEvent(
            event_type=EventType.TENSION_RESOLVED,
            actor_id=actor_id,
            payload={
                "relation_id": relation_id,
                "decision": decision.value,
                "rationale": rationale,
                "resolved_at": system_now().isoformat(),
            },
        )
        return self.append_event(event)

    def create_box(self, box: Box, actor_id: str = "sleep_worker") -> MemoryEvent:
        """Crée une Box dynamique (proposée par le Sleep ou créée par l'utilisateur)."""
        if box.status == BoxStatus.ACTIVE and actor_id != "user":
            raise OntologyViolationError(
                f"L'acteur '{actor_id}' doit proposer une Box ('proposed'), seule l'action humaine l'active directement."
            )
        event = MemoryEvent(
            event_type=EventType.BOX_CREATED,
            actor_id=actor_id,
            payload=box.model_dump(mode="json"),
        )
        return self.append_event(event)

    def transition_box(
        self, box_id: str, target_status: BoxStatus, actor_id: str = "user"
    ) -> MemoryEvent:
        """Fait évoluer le statut d'une Box (`active`, `cooled`, `archived`)."""
        status_to_event = {
            BoxStatus.ACTIVE: EventType.BOX_ACTIVATED,
            BoxStatus.COOLED: EventType.BOX_COOLED,
            BoxStatus.ARCHIVED: EventType.BOX_ARCHIVED,
        }
        event_type = status_to_event.get(target_status)
        if event_type is None:
            raise OntologyViolationError(
                f"Transition directe vers '{target_status}' non prise en charge via transition_box."
            )
        if target_status == BoxStatus.ACTIVE:
            assert_human_actor(actor_id, event_type.value)
        event = MemoryEvent(
            event_type=event_type,
            actor_id=actor_id,
            payload={"box_id": box_id, "target_status": target_status.value},
        )
        return self.append_event(event)

    def promote_claim_global(self, claim_id: str, actor_id: str = "user") -> MemoryEvent:
        """Promeut un claim vers `global_transversal` (Bigger Picture)."""
        assert_human_actor(actor_id, EventType.CLAIM_PROMOTED_GLOBAL.value)
        event = MemoryEvent(
            event_type=EventType.CLAIM_PROMOTED_GLOBAL,
            actor_id=actor_id,
            payload={"claim_id": claim_id},
        )
        return self.append_event(event)

    def propose_concept(
        self,
        concept: Concept,
        actor_id: str = "sleep_worker",
        claim_ids: list[str] | None = None,
    ) -> MemoryEvent:
        """Propose un concept de l'ontologie induite par l'usage."""
        if concept.status == ConceptStatus.VALIDATED and actor_id != "user":
            raise OntologyViolationError(
                f"L'acteur '{actor_id}' ne peut pas créer un concept déjà validé."
            )
        payload = concept.model_dump(mode="json")
        if claim_ids:
            payload["claim_ids"] = list(dict.fromkeys(claim_ids))
        event = MemoryEvent(
            event_type=EventType.CONCEPT_PROPOSED,
            actor_id=actor_id,
            payload=payload,
        )
        return self.append_event(event)

    def validate_concept(self, concept_id: str, actor_id: str = "user") -> MemoryEvent:
        """Valide un concept proposé (strictement réservé à l'humain)."""
        assert_human_actor(actor_id, EventType.CONCEPT_VALIDATED.value)
        event = MemoryEvent(
            event_type=EventType.CONCEPT_VALIDATED,
            actor_id=actor_id,
            payload={"concept_id": concept_id},
        )
        return self.append_event(event)

    def merge_concepts(
        self,
        source_concept_id: str,
        target_concept_id: str,
        actor_id: str = "user",
    ) -> MemoryEvent:
        """Fusionne `source_concept_id` dans `target_concept_id` (réservé à l'humain)."""
        assert_human_actor(actor_id, EventType.CONCEPT_MERGED.value)
        if source_concept_id == target_concept_id:
            raise OntologyViolationError("Impossible de fusionner un concept avec lui-même.")
        event = MemoryEvent(
            event_type=EventType.CONCEPT_MERGED,
            actor_id=actor_id,
            payload={
                "source_concept_id": source_concept_id,
                "target_concept_id": target_concept_id,
            },
        )
        return self.append_event(event)

    # ------------------------------------------------------------------
    # Projecteur déterministe
    # ------------------------------------------------------------------

    def _apply_event_to_projection(self, session: Session, event: MemoryEvent) -> None:
        p = event.payload
        etype = event.event_type

        if etype == EventType.SOURCE_INGESTED:
            session.add(
                SourceRow(
                    source_id=p["source_id"],
                    file_path=p["file_path"],
                    sha256_hash=p["sha256_hash"],
                    source_type=p["source_type"],
                    author_voice=p["author_voice"],
                    box_id=p.get("box_id"),
                    trust_tier=p["trust_tier"],
                    captured_at=p["captured_at"],
                )
            )
        elif etype == EventType.CLAIM_PROPOSED:
            session.add(
                ClaimRow(
                    claim_id=p["claim_id"],
                    claim_text=p["claim_text"],
                    claim_type=p["claim_type"],
                    voice=p["voice"],
                    author_id=p["author_id"],
                    source_id=p["source_id"],
                    evidence_quote=p["evidence_quote"],
                    evidence_char_start=p["evidence_char_start"],
                    evidence_char_end=p["evidence_char_end"],
                    box_id=p.get("box_id"),
                    scope=p.get("scope", ClaimScope.BOX_LOCAL.value),
                    domain_sensitivity=p.get("domain_sensitivity", "normal"),
                    review_status=p["review_status"],
                    valid_from=p["valid_from"],
                    valid_to=p.get("valid_to"),
                    learned_at=p["learned_at"],
                    access_count=p.get("access_count", 0),
                    last_accessed_at=p.get("last_accessed_at"),
                )
            )
            session.flush()
            for concept_id in p.get("concept_ids", []):
                session.add(
                    ClaimConceptRow(claim_id=p["claim_id"], concept_id=concept_id)
                )
        elif etype in (
            EventType.CLAIM_VALIDATED,
            EventType.CLAIM_REJECTED,
            EventType.CLAIM_EXPIRED,
        ):
            target_map = {
                EventType.CLAIM_VALIDATED: ReviewStatus.VALIDATED,
                EventType.CLAIM_REJECTED: ReviewStatus.REJECTED,
                EventType.CLAIM_EXPIRED: ReviewStatus.EXPIRED_UNREVIEWED,
            }
            claim = session.get(ClaimRow, p["claim_id"])
            if claim is None:
                raise EventStoreError(f"Claim introuvable : {p['claim_id']}")
            target = target_map[etype]
            validate_review_transition(ReviewStatus(claim.review_status), target)
            claim.review_status = target.value
        elif etype == EventType.RELATION_CREATED:
            from_claim = session.get(ClaimRow, p["from_claim_id"])
            to_claim = session.get(ClaimRow, p["to_claim_id"])
            if from_claim is None or to_claim is None:
                raise EventStoreError("from_claim_id ou to_claim_id introuvable pour RELATION_CREATED.")

            # Règle fondatrice : une contradiction avec un claim 'user' force une open_tension
            is_tension = bool(p.get("is_tension", False))
            tension_status = p.get("tension_status")
            if (
                p["relation_type"] == RelationType.CONTRADICTS.value
                and (
                    from_claim.voice == AuthorVoice.USER.value
                    or to_claim.voice == AuthorVoice.USER.value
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
                    is_tension=1 if is_tension else 0,
                    tension_status=tension_status,
                    created_at=p["created_at"],
                )
            )
        elif etype == EventType.TENSION_RESOLVED:
            rel = session.get(RelationRow, p["relation_id"])
            if rel is None or rel.is_tension == 0 or rel.tension_status is None:
                raise EventStoreError(f"Tension introuvable : {p['relation_id']}")
            decision = TensionStatus(p["decision"])
            validate_tension_transition(TensionStatus(rel.tension_status), decision)
            rel.tension_status = decision.value
        elif etype == EventType.BOX_CREATED:
            session.add(
                BoxRow(
                    box_id=p["box_id"],
                    slug=p["slug"],
                    display_name=p["display_name"],
                    status=p["status"],
                    created_at=p["created_at"],
                )
            )
        elif etype in (
            EventType.BOX_ACTIVATED,
            EventType.BOX_COOLED,
            EventType.BOX_ARCHIVED,
        ):
            box = session.get(BoxRow, p["box_id"])
            if box is None:
                raise EventStoreError(f"Box introuvable : {p['box_id']}")
            target = BoxStatus(p["target_status"])
            validate_box_transition(BoxStatus(box.status), target)
            box.status = target.value
        elif etype == EventType.CLAIM_PROMOTED_GLOBAL:
            claim = session.get(ClaimRow, p["claim_id"])
            if claim is None:
                raise EventStoreError(f"Claim introuvable : {p['claim_id']}")
            claim.scope = ClaimScope.GLOBAL_TRANSVERSAL.value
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
                session.add(
                    ClaimConceptRow(claim_id=claim_id, concept_id=p["concept_id"])
                )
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

            # Réattache les liens claim_concepts sans doublons
            src_links = session.execute(
                select(ClaimConceptRow).where(ClaimConceptRow.concept_id == src.concept_id)
            ).scalars().all()
            existing_dst_claims = set(
                session.execute(
                    select(ClaimConceptRow.claim_id).where(
                        ClaimConceptRow.concept_id == dst.concept_id
                    )
                ).scalars().all()
            )
            for link in src_links:
                if link.claim_id not in existing_dst_claims:
                    session.add(
                        ClaimConceptRow(claim_id=link.claim_id, concept_id=dst.concept_id)
                    )
                session.delete(link)

            src_learning = session.get(LearningStateRow, src.concept_id)
            if src_learning is not None:
                session.delete(src_learning)

            session.flush()
            session.delete(src)
        else:
            raise EventStoreError(f"Type d'événement non pris en charge : {etype}")

        # Flush après chaque événement pour préserver l'ordre strict des clés étrangères au replay
        session.flush()
