"""BrainService (v1.2.1) : couche métier pure orchestrant EventStore, VaultManager et silos sensibles."""

from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select

from brain.config import BrainSettings
from brain.domain.models import (
    Actor,
    Box,
    BoxBinding,
    Claim,
    ClaimEvidence,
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
    CaptureChannel,
    ClaimScope,
    ClaimType,
    ClockFn,
    DomainSensitivity,
    EpistemicClass,
    EpistemicMode,
    EventType,
    ExtractionPolicy,
    OntologyViolationError,
    RejectionKind,
    RelationType,
    ReviewState,
    SourceType,
    TensionStatus,
    UserStance,
    VolatilityTier,
    derive_trust_tier,
    format_utc_iso,
    generate_uuidv7,
    utc_now,
)
from brain.retrieval.embedder import Embedder
from brain.retrieval.hybrid_search import index_claim
from brain.retrieval.working_memory import WorkingMemoryResult, assemble_working_memory
from brain.security.secrets_scanner import scan_and_handle_secrets
from brain.storage.database import (
    ActorRow,
    BoxBindingRow,
    BoxRow,
    DatabaseManager,
    RelationRow,
    SourcePipelineRow,
    SourceRow,
)
from brain.storage.event_store import EventStore, EventStoreError
from brain.storage.segmenter import segment_l0_markdown
from brain.storage.vault_fs import (
    FrozenSource,
    VaultManager,
)


class BrainService:
    """Service cœur indépendant des protocoles (CLI, FastAPI, FastMCP)."""

    def __init__(
        self,
        settings: BrainSettings,
        *,
        db: DatabaseManager | None = None,
        clock: ClockFn = utc_now,
    ) -> None:
        self.settings = settings
        self.clock = clock
        self.db = db or DatabaseManager(settings.db_path)
        self.db.init_schema()
        self.store = EventStore(self.db, clock=clock)
        self.vault = VaultManager(settings, clock=clock)
        self._silos: dict[str, tuple[DatabaseManager, EventStore]] = {}
        self._assemblies: dict[str, set[str]] = {}

    def close(self) -> None:
        """Ferme proprement `brain.db` et tous les silos SQLite sensibles ouverts."""
        for silo_db, _ in self._silos.values():
            silo_db.dispose()
        self._silos.clear()
        self.db.dispose()

    # ------------------------------------------------------------------
    # Gestion des acteurs & silos sensibles (Option 4A)
    # ------------------------------------------------------------------

    def register_actor(self, actor: Actor, *, by_actor_id: str | None = None) -> MemoryEvent:
        return self.store.register_actor(actor, by_actor_id=by_actor_id)

    def ensure_default_actors(self, *, include_hook: bool = True) -> None:
        """Enregistre `user:cli`, `sleep_worker` et optionnellement `hook:claude_code` s'ils sont absents."""
        with self.db.session() as session:
            has_user = session.get(ActorRow, "user:cli") is not None
            has_sleep = session.get(ActorRow, "sleep_worker") is not None
            has_hook = session.get(ActorRow, "hook:claude_code") is not None
        if not has_user:
            self.register_actor(
                Actor(
                    actor_id="user:cli",
                    actor_kind=ActorKind.HUMAN_CHANNEL,
                    may_write_user_voice=True,
                    may_resolve=True,
                    created_at=self.clock(),
                )
            )
        if not has_sleep:
            self.register_actor(
                Actor(
                    actor_id="sleep_worker",
                    actor_kind=ActorKind.SYSTEM,
                    created_at=self.clock(),
                ),
                by_actor_id="user:cli",
            )
        if include_hook and not has_hook:
            self.register_actor(
                Actor(
                    actor_id="hook:claude_code",
                    actor_kind=ActorKind.TRUSTED_HOOK,
                    may_write_user_voice=True,
                    may_resolve=False,
                    created_at=self.clock(),
                ),
                by_actor_id="user:cli",
            )

    def revoke_actor_key(self, target_actor_id: str, *, actor_id: str) -> MemoryEvent:
        return self.store.revoke_actor_key(target_actor_id, actor_id=actor_id)

    def _get_box_row(self, box_id: str) -> BoxRow:
        with self.db.session() as session:
            row = session.get(BoxRow, box_id)
            if row is None:
                raise EventStoreError(f"Box introuvable : {box_id}")
            return row

    def _get_store_for_box(self, box_id: str | None) -> tuple[EventStore, BoxRow | None]:
        if box_id is None:
            return self.store, None
        box_row = self._get_box_row(box_id)
        if not box_row.is_sensitive:
            return self.store, box_row
        if box_row.status == BoxStatus.PURGED.value:
            raise OntologyViolationError(f"La box sensible '{box_row.slug}' a été purgée.")
        return self._open_sensitive_silo(box_row.slug), box_row

    def _open_sensitive_silo(self, slug: str) -> EventStore:
        if slug not in self._silos:
            silo_db = DatabaseManager.for_sensitive_box(self.settings.sensitive_db_dir, slug)
            silo_store = EventStore(silo_db, clock=self.clock)
            self._silos[slug] = (silo_db, silo_store)
        return self._silos[slug][1]

    def _sync_actor_to_silo(self, silo_store: EventStore, actor_id: str) -> None:
        with self.db.session() as main_sess:
            actor_row = main_sess.get(ActorRow, actor_id)
            if actor_row is None:
                raise EventStoreError(f"Acteur inconnu : {actor_id}")
        with silo_store.db.session() as silo_sess:
            if silo_sess.get(ActorRow, actor_id) is not None:
                return
        actor = Actor(
            actor_id=actor_row.actor_id,
            actor_kind=ActorKind(actor_row.actor_kind),
            may_write_user_voice=bool(actor_row.may_write_user_voice),
            may_resolve=bool(actor_row.may_resolve),
            api_key_hash=actor_row.api_key_hash,
            created_at=actor_row.created_at,
        )
        silo_store.register_actor(actor, by_actor_id=actor.actor_id)

    def create_box(
        self,
        *,
        slug: str,
        display_name: str,
        actor_id: str,
        status: BoxStatus = BoxStatus.ACTIVE,
        is_sensitive: bool = False,
        volatility_tier: VolatilityTier = VolatilityTier.SLOW_MOVING,
    ) -> Box:
        """Crée une Box (et son silo autonome `box_<slug>.sqlite` + `vault-sensitive/` si sensible)."""
        rel_silo_db: str | None = None
        if is_sensitive:
            rel_silo_db = f"sensitive_boxes/box_{slug}.sqlite"
        box = Box(
            slug=slug,
            display_name=display_name,
            status=status,
            is_sensitive=is_sensitive,
            db_path=rel_silo_db,
            volatility_tier=volatility_tier,
            created_at=self.clock(),
        )
        # Registre dans brain.db uniquement (aucun contenu sensible n'y entre)
        self.store.create_box(box, actor_id=actor_id)

        if is_sensitive:
            (self.vault.vault_sensitive_dir / slug / "sources").mkdir(parents=True, exist_ok=True)
            silo_store = self._open_sensitive_silo(slug)
            self._sync_actor_to_silo(silo_store, actor_id)
            silo_store.create_box(box, actor_id=actor_id)

        return box

    def purge_sensitive_box(self, box_id: str, *, actor_id: str) -> MemoryEvent:
        """Purge physique totale d'une box sensible : silo SQLite + `vault-sensitive/<slug>/` + pierre tombale."""
        box_row = self._get_box_row(box_id)
        if not box_row.is_sensitive:
            raise OntologyViolationError("purge_sensitive_box ne s'applique qu'aux boxes sensibles.")

        slug = box_row.slug
        # Validation droits + pierre tombale sans contenu dans brain.db
        tombstone = self.store.transition_box(box_id, BoxStatus.PURGED, actor_id=actor_id)

        if slug in self._silos:
            silo_db, _ = self._silos.pop(slug)
            silo_db.dispose()

        silo_file = (self.settings.sensitive_db_dir / f"box_{slug}.sqlite").resolve()
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(f"{silo_file}{suffix}")
            if candidate.exists():
                candidate.unlink()

        self.vault.purge_sensitive_box_files(slug)
        return tombstone

    # ------------------------------------------------------------------
    # Capture, figeage L0 & segmentation déterministe
    # ------------------------------------------------------------------

    def capture_and_freeze(
        self,
        content: str,
        *,
        source_type: SourceType,
        capture_channel: CaptureChannel,
        actor_id: str,
        source_origin: str | None = None,
        box_id: str | None = None,
        sensitivity_level: DomainSensitivity = DomainSensitivity.NORMAL,
        extraction_policy: ExtractionPolicy = ExtractionPolicy.OWN_SEGMENTS,
        contains_external_paste: bool = False,
        attachment_path: str | None = None,
        source_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> tuple[Source, list[SourceSegment], FrozenSource]:
        """Scanner de secrets -> normalisation NFC/LF -> figeage L0 -> segmentation -> `SOURCE_INGESTED`."""
        actor_row = self.store._get_actor(actor_id)
        target_store, box_row = self._get_store_for_box(box_id)

        is_sensitive_box = bool(box_row and box_row.is_sensitive)
        effective_sensitivity = (
            DomainSensitivity.SENSITIVE if is_sensitive_box else sensitivity_level
        )
        box_slug = box_row.slug if box_row else None

        # Politique §6.A : rejet sur CLI/import/MCP ; rédaction tracée `[REDACTED_SECRET]` sur hook auto
        redact_mode = (
            ActorKind(actor_row.actor_kind) == ActorKind.TRUSTED_HOOK
            and capture_channel == CaptureChannel.CLAUDE_CODE_HOOK
        )
        scan_result = scan_and_handle_secrets(content, redact=redact_mode)

        if is_sensitive_box:
            self._sync_actor_to_silo(target_store, actor_id)

        sid = source_id or generate_uuidv7()
        captured = self.vault.capture_to_inbox(
            scan_result.cleaned_text,
            source_type,
            actor_id=actor_id,
            sensitivity_level=effective_sensitivity,
            box_slug=box_slug,
            contains_external_paste=contains_external_paste,
            metadata=metadata,
            source_id=sid,
        )
        frozen = self.vault.freeze_to_l0(
            captured.inbox_path,
            is_sensitive_box=is_sensitive_box,
            box_slug=box_slug,
            captured_at=captured.captured_at,
        )

        trust_tier = derive_trust_tier(
            ActorKind(actor_row.actor_kind), capture_channel, source_type
        )
        segments = segment_l0_markdown(
            frozen.full_text,
            source_id=frozen.source_id,
            source_type=source_type,
            actor_may_write_user_voice=bool(actor_row.may_write_user_voice),
        )
        source = Source(
            source_id=frozen.source_id,
            file_path=frozen.relative_path,
            attachment_path=attachment_path,
            sha256_hash=frozen.sha256_hash,
            source_type=source_type,
            source_origin=source_origin or actor_id,
            capture_channel=capture_channel,
            actor_id=actor_id,
            box_id=box_id,
            sensitivity_level=effective_sensitivity,
            trust_tier=trust_tier,
            extraction_policy=extraction_policy,
            captured_at=frozen.captured_at,
        )
        target_store.ingest_source(source, segments, actor_id=actor_id)

        if scan_result.redacted:
            target_store.append_event(
                MemoryEvent(
                    event_type=EventType.SECRET_REDACTED,
                    actor_id=actor_id,
                    payload={
                        "source_id": source.source_id,
                        "rules": sorted({f.rule_name for f in scan_result.findings}),
                        "count": len(scan_result.findings),
                    },
                    created_at=self.clock(),
                )
            )

        now_iso = format_utc_iso(self.clock())
        with target_store.db.session() as session:
            for stage in ("frozen", "segmented"):
                session.add(
                    SourcePipelineRow(
                        source_id=source.source_id,
                        stage=stage,
                        status="done",
                        attempts=1,
                        last_error=None,
                        updated_at=now_iso,
                    )
                )

        return source, segments, frozen

    # ------------------------------------------------------------------
    # Claims, Relations & Exposition
    # ------------------------------------------------------------------

    def propose_claim_from_segment(
        self,
        *,
        claim_text: str,
        claim_type: ClaimType,
        source_id: str,
        segment: SourceSegment,
        evidence_quote: str,
        actor_id: str,
        author_ref: str,
        box_id: str | None = None,
        scope: ClaimScope = ClaimScope.BOX_LOCAL,
        user_stance: UserStance | None = None,
        epistemic_mode: EpistemicMode = EpistemicMode.ASSERTED,
        attribution: str | None = None,
        qualifier: str | None = None,
        epistemic_class: EpistemicClass = EpistemicClass.STANDARD,
        derived_by_model: str | None = None,
        derived_by_prompt: str | None = None,
        derived_by_version: str | None = None,
    ) -> tuple[Claim, ClaimEvidence]:
        """Localise la citation dans le segment unique et émet `CLAIM_PROPOSED` dans le bon silo."""
        target_store, box_row = self._get_store_for_box(box_id)
        is_sensitive_box = bool(box_row and box_row.is_sensitive)
        box_slug = box_row.slug if box_row else None
        if is_sensitive_box:
            self._sync_actor_to_silo(target_store, actor_id)

        actor_row = self.store._get_actor(actor_id)
        with target_store.db.session() as session:
            src_row = session.get(SourceRow, source_id)
            if src_row is None:
                raise EventStoreError(f"Source introuvable : {source_id}")

        char_start, char_end = self.vault.locate_quote_in_l0(
            src_row.file_path,
            evidence_quote,
            segment=segment,
            sensitive_box_slug=box_slug if is_sensitive_box else None,
        )

        review_state = (
            ReviewState.SELF_AUTHORED
            if (
                ActorKind(actor_row.actor_kind) == ActorKind.HUMAN_CHANNEL
                and segment.voice == AuthorVoice.USER
            )
            else ReviewState.UNREVIEWED
        )
        effective_class = (
            EpistemicClass.EXPLORATORY
            if src_row.trust_tier == "agent_submitted"
            else epistemic_class
        )

        now = self.clock()
        claim = Claim(
            claim_text=claim_text,
            claim_type=claim_type,
            user_stance=user_stance if segment.voice == AuthorVoice.USER else None,
            epistemic_mode=epistemic_mode,
            attribution=attribution,
            qualifier=qualifier,
            voice=segment.voice,
            proposed_by=actor_id,
            author_ref=author_ref,
            box_id=box_id,
            scope=scope,
            domain_sensitivity=(
                DomainSensitivity.SENSITIVE
                if is_sensitive_box
                else DomainSensitivity(src_row.sensitivity_level)
            ),
            review_state=review_state,
            epistemic_class=effective_class,
            derived_by_model=derived_by_model,
            derived_by_prompt=derived_by_prompt,
            derived_by_version=derived_by_version,
            learned_at=now,
        )
        evidence = ClaimEvidence(
            claim_id=claim.claim_id,
            source_id=source_id,
            segment_id=segment.segment_id,
            quote=evidence_quote,
            char_start=char_start,
            char_end=char_end,
            is_primary=True,
            source_origin=src_row.source_origin,
            verified_at=now,
        )
        target_store.propose_claim(claim, evidence, actor_id=actor_id)
        return claim, evidence

    def validate_claim(
        self, claim_id: str, *, actor_id: str, box_id: str | None = None, rationale: str | None = None
    ) -> MemoryEvent:
        target_store, _ = self._get_store_for_box(box_id)
        return target_store.validate_claim(claim_id, actor_id=actor_id, rationale=rationale)

    def reject_claim(
        self,
        claim_id: str,
        rejection_kind: RejectionKind,
        *,
        actor_id: str,
        box_id: str | None = None,
        rationale: str | None = None,
    ) -> MemoryEvent:
        target_store, _ = self._get_store_for_box(box_id)
        return target_store.reject_claim(
            claim_id, rejection_kind, actor_id=actor_id, rationale=rationale
        )

    def reopen_claim(
        self, claim_id: str, *, actor_id: str, box_id: str | None = None, rationale: str | None = None
    ) -> MemoryEvent:
        target_store, _ = self._get_store_for_box(box_id)
        return target_store.reopen_claim(claim_id, actor_id=actor_id, rationale=rationale)

    def create_relation(
        self, relation: Relation, *, actor_id: str, box_id: str | None = None
    ) -> MemoryEvent:
        target_store, _ = self._get_store_for_box(box_id)
        event = target_store.create_relation(relation, actor_id=actor_id)
        # Propagation AGM (§2.4) : un `supersedes` marque `needs_recheck=1` sur les `depends_on`
        if relation.relation_type == RelationType.SUPERSEDES:
            with target_store.db.session() as session:
                dep_claim_ids = (
                    session.execute(
                        select(RelationRow.from_claim_id).where(
                            RelationRow.to_claim_id == relation.to_claim_id,
                            RelationRow.relation_type == RelationType.DEPENDS_ON.value,
                        )
                    )
                    .scalars()
                    .all()
                )
            for dep_cid in dep_claim_ids:
                if dep_cid != relation.from_claim_id:
                    target_store.mark_claim_recheck(
                        dep_cid,
                        actor_id=actor_id,
                        superseded_by=relation.from_claim_id,
                    )
        return event

    def resolve_tension(
        self,
        relation_id: str,
        decision: TensionStatus,
        *,
        actor_id: str,
        box_id: str | None = None,
        rationale: str | None = None,
    ) -> MemoryEvent:
        target_store, _ = self._get_store_for_box(box_id)
        return target_store.resolve_tension(
            relation_id, decision, actor_id=actor_id, rationale=rationale
        )

    def defer_tension(
        self,
        relation_id: str,
        snoozed_until: datetime,
        *,
        actor_id: str,
        box_id: str | None = None,
        rationale: str | None = None,
    ) -> MemoryEvent:
        target_store, _ = self._get_store_for_box(box_id)
        return target_store.defer_tension(
            relation_id, snoozed_until, actor_id=actor_id, rationale=rationale
        )

    def promote_claim_global(
        self, claim_id: str, *, actor_id: str, box_id: str | None = None
    ) -> MemoryEvent:
        """Promeut un claim non sensible vers `global_transversal`."""
        target_store, box_row = self._get_store_for_box(box_id)
        if box_row is not None and box_row.is_sensitive:
            raise OntologyViolationError(
                "Une box sensible ne peut pas promouvoir de contenu vers global_transversal."
            )
        return target_store.promote_claim_global(claim_id, actor_id=actor_id)

    def cite_claim(
        self,
        claim_id: str,
        *,
        actor_id: str,
        assembly_id: str | None = None,
        box_id: str | None = None,
    ) -> MemoryEvent:
        target_store, box_row = self._get_store_for_box(box_id)
        if box_row and box_row.is_sensitive:
            self._sync_actor_to_silo(target_store, actor_id)
        return target_store.cite_claim(claim_id, actor_id=actor_id, assembly_id=assembly_id)

    def record_exposure(
        self, claim_ids: list[str], *, box_id: str | None = None
    ) -> list[MemoryEvent]:
        target_store, box_row = self._get_store_for_box(box_id)
        if box_row and box_row.is_sensitive:
            self._sync_actor_to_silo(target_store, "sleep_worker")
        return target_store.record_exposure(
            claim_ids,
            escalation_threshold=self.settings.exposure_escalation_threshold,
        )

    @staticmethod
    def normalize_binding_value(binding_type: str, binding_value: str) -> str:
        """Normalise une valeur de liaison (`repo_path` résolu POSIX, sinon trim strict)."""
        if binding_type == "repo_path":
            return Path(binding_value).resolve().as_posix()
        return binding_value.strip()

    def bind_box(
        self,
        box_id: str,
        *,
        binding_type: str,
        binding_value: str,
        actor_id: str,
    ) -> MemoryEvent:
        normalized = self.normalize_binding_value(binding_type, binding_value)
        binding = BoxBinding(
            box_id=box_id,
            binding_type=binding_type,
            binding_value=normalized,
        )
        return self.store.bind_box(binding, actor_id=actor_id)

    def resolve_box_by_binding(self, binding_type: str, binding_value: str) -> BoxRow | None:
        """Résout une Box active/refroidie depuis un binding (avec remontée parent pour `repo_path`)."""
        norm = self.normalize_binding_value(binding_type, binding_value)
        candidates = [norm]
        if binding_type == "repo_path":
            for parent in Path(norm).parents:
                p_str = parent.as_posix()
                if p_str not in candidates:
                    candidates.append(p_str)

        with self.db.session() as session:
            rows = list(
                session.execute(
                    select(BoxBindingRow).where(BoxBindingRow.binding_type == binding_type)
                )
                .scalars()
                .all()
            )
            by_val = {r.binding_value: r.box_id for r in rows}
            for cand in candidates:
                matched_box_id = by_val.get(cand)
                if matched_box_id is None:
                    continue
                box_row = session.get(BoxRow, matched_box_id)
                if box_row is not None and box_row.status not in (
                    BoxStatus.ARCHIVED.value,
                    BoxStatus.DELETED.value,
                    BoxStatus.PURGED.value,
                ):
                    return box_row
        return None

    def list_box_bindings(self, box_id: str | None = None) -> list[BoxBinding]:
        """Liste les liaisons `box_bindings` enregistrées."""
        with self.db.session() as session:
            stmt = select(BoxBindingRow).order_by(
                BoxBindingRow.binding_type.asc(), BoxBindingRow.binding_value.asc()
            )
            if box_id is not None:
                stmt = stmt.where(BoxBindingRow.box_id == box_id)
            rows = list(session.execute(stmt).scalars().all())
        return [
            BoxBinding(
                binding_id=r.binding_id,
                box_id=r.box_id,
                binding_type=r.binding_type,
                binding_value=r.binding_value,
            )
            for r in rows
        ]

    def record_source_dependency(
        self, dependency: SourceDependency, *, actor_id: str, box_id: str | None = None
    ) -> MemoryEvent:
        target_store, _ = self._get_store_for_box(box_id)
        return target_store.record_source_dependency(dependency, actor_id=actor_id)

    # ------------------------------------------------------------------
    # Mémoire de Travail Niveau 1 (zéro LLM)
    # ------------------------------------------------------------------

    def assemble_working_memory(
        self,
        query: str,
        embedder: Embedder,
        *,
        active_box_id: str | None = None,
        token_budget: int | None = None,
    ) -> WorkingMemoryResult:
        """Assemble les 3 canaux Niveau 1 et mémorise `(assembly_id -> served_claim_ids)`."""
        target_store, box_row = self._get_store_for_box(active_box_id)
        if box_row and box_row.is_sensitive:
            self._sync_actor_to_silo(target_store, "sleep_worker")

        budget = (
            self.settings.working_memory_token_budget
            if token_budget is None
            else token_budget
        )
        result = assemble_working_memory(
            target_store.db,
            target_store,
            query,
            embedder,
            active_box_id=active_box_id,
            token_budget=budget,
            escalation_threshold=self.settings.exposure_escalation_threshold,
            clock=self.clock,
        )
        self._assemblies[result.assembly_id] = set(result.served_claim_ids)
        return result

    def index_claim(
        self, claim_id: str, embedder: Embedder, *, box_id: str | None = None
    ) -> bool:
        target_store, _ = self._get_store_for_box(box_id)
        return index_claim(target_store.db, claim_id, embedder, clock=self.clock)
