"""Tests Golden Corpus, AGM supersedes et test de propriété de rejeu intégral (Étape 1.D)."""

import hashlib
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from brain.config import BrainSettings
from brain.core import BrainService
from brain.domain import (
    Actor,
    ActorKind,
    AuthorVoice,
    Box,
    BoxStatus,
    CaptureChannel,
    Claim,
    ClaimEvidence,
    ClaimScope,
    ClaimType,
    Concept,
    EpistemicClass,
    RejectionKind,
    Relation,
    RelationType,
    ReviewState,
    SegmentOriginKind,
    SegmentSpeaker,
    Source,
    SourceSegment,
    SourceType,
    TensionStatus,
    TrustTier,
    UserStance,
)
from brain.storage import DatabaseManager, EventStore

GOLDEN_FIXTURE = Path(__file__).parent / "fixtures" / "golden_events_v1.jsonl"


def _sha(text_val: str) -> str:
    return hashlib.sha256(text_val.encode("utf-8")).hexdigest()


def test_golden_events_v1_replay_from_blank_db(tmp_path: Path):
    """Critère §10.1 : rejeu fidèle du corpus golden v1 sur une base SQLite entièrement vierge."""
    db = DatabaseManager(tmp_path / "golden_blank.db")
    db.init_schema()
    store = EventStore(db)

    imported = store.import_events_jsonl(GOLDEN_FIXTURE, rebuild=True)
    assert imported == 16

    snap = store.snapshot_state()
    assert len(snap["actors"]) == 2
    assert len(snap["boxes"]) == 1
    assert len(snap["box_bindings"]) == 1
    assert len(snap["sources"]) == 2
    assert len(snap["source_segments"]) == 2
    assert len(snap["source_dependencies"]) == 1
    assert len(snap["claims"]) == 2
    assert len(snap["claim_evidence"]) == 2
    assert snap["claim_usage"][0]["cited_count"] == 1
    assert len(snap["concepts"]) == 1
    assert snap["concepts"][0]["status"] == "validated"
    assert len(snap["claim_concepts"]) == 2

    # Le claim a1 a conservé `review_state='validated'` tout en portant `needs_recheck=1` (AGM)
    a1 = next(c for c in snap["claims"] if c["claim_id"] == "claim-golden-a1")
    assert a1["review_state"] == ReviewState.VALIDATED.value
    assert a1["needs_recheck"] == 1
    assert a1["scope"] == ClaimScope.GLOBAL_TRANSVERSAL.value

    # Deuxième rebuild complet depuis zero -> strictement idempotent
    store.rebuild_projections()
    assert store.snapshot_state() == snap
    db.dispose()


def test_agm_supersedes_propagates_needs_recheck_without_losing_review_state(tmp_path: Path):
    fixed_now = datetime(2026, 12, 1, 16, 0, 0, tzinfo=UTC)
    settings = BrainSettings(
        _env_file=None,
        data_dir=tmp_path / "data",
        vault_dir=tmp_path / "vault",
        vault_sensitive_dir=tmp_path / "vault-sensitive",
        db_path=tmp_path / "data" / "brain.db",
        vault_git_auto_commit=False,
    )
    svc = BrainService(settings, clock=lambda: fixed_now)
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

    src, segs, _ = svc.capture_and_freeze(
        "Décision initiale A.\nDérivée B qui dépend de A.\nNouvelle décision C.",
        source_type=SourceType.USER_NOTE,
        capture_channel=CaptureChannel.CLI,
        actor_id="user:cli",
    )
    c_a, _ = svc.propose_claim_from_segment(
        claim_text="Décision initiale A.",
        claim_type=ClaimType.DECISION,
        source_id=src.source_id,
        segment=segs[0],
        evidence_quote="Décision initiale A.",
        actor_id="user:cli",
        author_ref="user",
        user_stance=UserStance.DECISION,
    )
    c_b, _ = svc.propose_claim_from_segment(
        claim_text="Dérivée B qui dépend de A.",
        claim_type=ClaimType.PROCEDURE,
        source_id=src.source_id,
        segment=segs[0],
        evidence_quote="Dérivée B qui dépend de A.",
        actor_id="sleep_worker",
        author_ref=f"source:{src.source_id}",
    )
    svc.validate_claim(c_b.claim_id, actor_id="user:cli")

    c_c, _ = svc.propose_claim_from_segment(
        claim_text="Nouvelle décision C.",
        claim_type=ClaimType.DECISION,
        source_id=src.source_id,
        segment=segs[0],
        evidence_quote="Nouvelle décision C.",
        actor_id="user:cli",
        author_ref="user",
        user_stance=UserStance.DECISION,
    )

    # B depends_on A
    svc.create_relation(
        Relation(
            from_claim_id=c_b.claim_id,
            to_claim_id=c_a.claim_id,
            relation_type=RelationType.DEPENDS_ON,
            rationale="B repose sur A.",
            detected_by="sleep_worker",
        ),
        actor_id="sleep_worker",
    )
    # C supersedes A -> B passe automatiquement à needs_recheck=1 SANS perdre review_state='validated'
    svc.create_relation(
        Relation(
            from_claim_id=c_c.claim_id,
            to_claim_id=c_a.claim_id,
            relation_type=RelationType.SUPERSEDES,
            rationale="C remplace A.",
            detected_by="user:cli",
        ),
        actor_id="user:cli",
    )

    snap = svc.store.snapshot_state()
    b_row = next(c for c in snap["claims"] if c["claim_id"] == c_b.claim_id)
    assert b_row["needs_recheck"] == 1
    assert b_row["review_state"] == ReviewState.VALIDATED.value

    svc.store.clear_claim_recheck(c_b.claim_id, actor_id="user:cli")
    snap2 = svc.store.snapshot_state()
    b_row2 = next(c for c in snap2["claims"] if c["claim_id"] == c_b.claim_id)
    assert b_row2["needs_recheck"] == 0

    svc.close()


@pytest.mark.parametrize("seed", list(range(10)))
def test_property_random_event_sequences_replay_identically_from_jsonl(tmp_path: Path, seed: int):
    """Test de propriété (§10.1) : séquences aléatoires valides -> JSONL -> rejeu sur DB vierge identique."""
    rng = random.Random(seed)
    tick = {"t": datetime(2026, 12, 1, 8, 0, 0, tzinfo=UTC)}

    def _clock() -> datetime:
        cur = tick["t"]
        tick["t"] = cur + timedelta(seconds=1)
        return cur

    db_orig = DatabaseManager(tmp_path / f"orig_{seed}.db")
    db_orig.init_schema()
    store_orig = EventStore(db_orig, clock=_clock)

    store_orig.register_actor(
        Actor(
            actor_id="user:cli",
            actor_kind=ActorKind.HUMAN_CHANNEL,
            may_write_user_voice=True,
            may_resolve=True,
        )
    )
    store_orig.register_actor(
        Actor(actor_id="sleep_worker", actor_kind=ActorKind.SYSTEM),
        by_actor_id="user:cli",
    )
    store_orig.register_actor(
        Actor(actor_id="mcp:claude_code", actor_kind=ActorKind.MCP_CLIENT),
        by_actor_id="user:cli",
    )

    boxes: list[Box] = []
    for idx in range(rng.randint(1, 3)):
        b = Box(
            slug=f"box-{seed}-{idx}",
            display_name=f"Box {idx}",
            status=rng.choice([BoxStatus.PROPOSED, BoxStatus.ACTIVE]),
        )
        actor = "sleep_worker" if b.status == BoxStatus.PROPOSED else "user:cli"
        store_orig.create_box(b, actor_id=actor)
        if b.status == BoxStatus.PROPOSED and rng.random() < 0.7:
            store_orig.transition_box(b.box_id, BoxStatus.ACTIVE, actor_id="user:cli")
        boxes.append(b)

    sources_and_segs: list[tuple[Source, SourceSegment]] = []
    for s_idx in range(rng.randint(2, 5)):
        is_user = rng.random() < 0.5
        box_id = rng.choice(boxes).box_id
        actor_id = "user:cli" if is_user else rng.choice(["sleep_worker", "mcp:claude_code"])
        channel = (
            CaptureChannel.CLI
            if is_user
            else (CaptureChannel.MCP if actor_id == "mcp:claude_code" else CaptureChannel.IMPORT_LOCAL)
        )
        trust = (
            TrustTier.USER_VERBATIM
            if is_user
            else (TrustTier.AGENT_SUBMITTED if actor_id == "mcp:claude_code" else TrustTier.VERIFIED_REF)
        )
        src = Source(
            file_path=f"2026/12/src_{seed}_{s_idx}.md",
            sha256_hash=_sha(f"body-{seed}-{s_idx}"),
            source_type=SourceType.USER_NOTE if is_user else SourceType.BOOK_CHAPTER,
            source_origin="user" if is_user else f"book:{seed}_{s_idx}",
            capture_channel=channel,
            actor_id=actor_id,
            box_id=box_id,
            trust_tier=trust,
        )
        seg = SourceSegment(
            source_id=src.source_id,
            seg_index=0,
            char_start=50,
            char_end=150,
            speaker=SegmentSpeaker.USER if is_user else SegmentSpeaker.EXTERNAL_AUTHOR,
            origin_kind=SegmentOriginKind.OWN if is_user else SegmentOriginKind.EXTERNAL_TEXT,
            voice=AuthorVoice.USER if is_user else AuthorVoice.AUGMENTED,
        )
        store_orig.ingest_source(src, [seg], actor_id=actor_id)
        sources_and_segs.append((src, seg))

    claims: list[Claim] = []
    for c_idx in range(rng.randint(4, 10)):
        src, seg = rng.choice(sources_and_segs)
        is_user = seg.voice == AuthorVoice.USER
        proposer = "user:cli" if is_user else src.actor_id
        if src.trust_tier == TrustTier.AGENT_SUBMITTED:
            eclass = EpistemicClass.EXPLORATORY
            author_ref = "mcp:claude_code"
        else:
            eclass = EpistemicClass.STANDARD
            author_ref = "user" if is_user else f"source:{src.source_id}"

        c = Claim(
            claim_text=f"Claim {seed}-{c_idx}",
            claim_type=rng.choice([ClaimType.FACT, ClaimType.POSITION, ClaimType.DECISION]),
            user_stance=UserStance.DECISION if is_user else None,
            voice=seg.voice,
            proposed_by=proposer,
            author_ref=author_ref,
            box_id=src.box_id,
            review_state=ReviewState.SELF_AUTHORED if is_user else ReviewState.UNREVIEWED,
            epistemic_class=eclass,
        )
        ev = ClaimEvidence(
            claim_id=c.claim_id,
            source_id=src.source_id,
            segment_id=seg.segment_id,
            quote=f"quote-{seed}-{c_idx}",
            char_start=60,
            char_end=90,
            source_origin=src.source_origin,
        )
        store_orig.propose_claim(c, ev, actor_id=proposer)
        claims.append(c)

        # Opérations aléatoires valides sur le claim
        if not is_user:
            roll = rng.random()
            if roll < 0.35:
                store_orig.validate_claim(c.claim_id, actor_id="user:cli")
            elif roll < 0.65:
                kind = rng.choice([RejectionKind.GARBAGE, RejectionKind.REFUTED])
                rat = "Preuve insuffisante" if kind == RejectionKind.REFUTED else None
                store_orig.reject_claim(c.claim_id, kind, actor_id="user:cli", rationale=rat)
                if kind == RejectionKind.REFUTED and rng.random() < 0.5:
                    store_orig.reopen_claim(c.claim_id, actor_id="user:cli")

        if rng.random() < 0.4:
            store_orig.cite_claim(c.claim_id, actor_id="mcp:claude_code", assembly_id=f"asm-{c_idx}")

    # Relations & tensions aléatoires
    if len(claims) >= 2:
        for _ in range(rng.randint(1, 3)):
            c1, c2 = rng.sample(claims, 2)
            rtype = rng.choice([RelationType.SUPPORTS, RelationType.CONTRADICTS, RelationType.DEPENDS_ON])
            rel = Relation(
                from_claim_id=c1.claim_id,
                to_claim_id=c2.claim_id,
                relation_type=rtype,
                rationale="Lien généré",
                detected_by="sleep_worker",
            )
            store_orig.create_relation(rel, actor_id="sleep_worker")
            if rtype == RelationType.CONTRADICTS and c2.voice == AuthorVoice.USER and rng.random() < 0.6:
                store_orig.resolve_tension(
                    rel.relation_id,
                    rng.choice([TensionStatus.RESOLVED_KEEP_USER, TensionStatus.RESOLVED_COEXIST]),
                    actor_id="user:cli",
                )

    # Concepts + fusion aléatoire
    cpts = [Concept(canonical_name=f"Concept-{seed}-{i}") for i in range(2)]
    for cpt in cpts:
        store_orig.propose_concept(
            cpt, actor_id="sleep_worker", claim_ids=[rng.choice(claims).claim_id]
        )
    if rng.random() < 0.5:
        store_orig.merge_concepts(cpts[1].concept_id, cpts[0].concept_id, actor_id="user:cli")

    # Export JSONL -> Rejeu sur base entièrement VIERGE -> État & journal strictement identiques
    jsonl_file = tmp_path / f"prop_{seed}.jsonl"
    exported = store_orig.export_events_jsonl(jsonl_file)

    db_replayed = DatabaseManager(tmp_path / f"replayed_{seed}.db")
    db_replayed.init_schema()
    store_replayed = EventStore(db_replayed, clock=_clock)
    imported = store_replayed.import_events_jsonl(jsonl_file, rebuild=True)

    assert imported == exported
    assert store_replayed.list_events() == store_orig.list_events()
    assert store_replayed.snapshot_state() == store_orig.snapshot_state()

    db_orig.dispose()
    db_replayed.dispose()
