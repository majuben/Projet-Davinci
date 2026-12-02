"""Serveur FastMCP (v1.2.1 §7.1) : adaptateur mince strictement sans validation humaine."""

from dataclasses import asdict
from typing import Any

from fastmcp import FastMCP
from sqlalchemy import select

from brain.core.service import BrainService
from brain.domain.models import SourceSegment
from brain.domain.ontology import (
    AuthorVoice,
    ClaimScope,
    ClaimType,
    EpistemicClass,
    EpistemicMode,
    OntologyViolationError,
    SegmentOriginKind,
    SegmentSpeaker,
    SourceType,
    VolatilityTier,
)
from brain.pipelines.ingestion import fetch_source as pipeline_fetch_source
from brain.retrieval.embedder import Embedder, FastEmbedder
from brain.retrieval.hybrid_search import SearchFilters
from brain.retrieval.hybrid_search import search_memory as hybrid_search_memory
from brain.security.auth import authenticate_api_key
from brain.storage.database import ActorRow, SourceSegmentRow


def create_mcp_server(
    service: BrainService,
    *,
    embedder: Embedder | None = None,
    default_actor_id: str | None = None,
    server_name: str = "SecondBrainCore",
) -> FastMCP:
    """Construit le serveur FastMCP exposant exclusivement les 11 outils §7.1 (hors validation)."""
    mcp = FastMCP(name=server_name)
    active_embedder: Embedder = embedder or FastEmbedder(
        model_name=service.settings.embedding_model,
        dim=service.settings.embedding_dim,
    )

    def _resolve_actor(api_key: str | None) -> ActorRow:
        if api_key is not None and api_key.strip():
            return authenticate_api_key(service.db, api_key)
        if default_actor_id is not None:
            return service.store._get_actor(default_actor_id)
        raise PermissionError("Clé API MCP requise (`api_key`).")

    @mcp.tool(name="get_profile")
    def get_profile(
        domains: list[str] | None = None,
        api_key: str | None = None,
    ) -> dict[str, Any]:
        """Lit le profil noyau (< 800 tokens) et les sous-profils explicitement demandés."""
        _resolve_actor(api_key)
        return service.get_profile(domains)

    @mcp.tool(name="assemble_working_memory")
    def assemble_working_memory(
        query: str,
        active_box: str | None = None,
        token_budget: int = 4000,
        api_key: str | None = None,
    ) -> dict[str, Any]:
        """Assemble la Mémoire de Travail Niveau 1 (3 canaux, <memory_data_<nonce>>, zéro LLM)."""
        _resolve_actor(api_key)
        res = service.assemble_working_memory(
            query,
            active_embedder,
            active_box_id=active_box,
            token_budget=token_budget,
        )
        return {
            "assembly_id": res.assembly_id,
            "assembled_at": res.assembled_at,
            "active_box_id": res.active_box_id,
            "nonce": res.nonce,
            "token_budget": token_budget,
            "token_estimate": res.token_estimate,
            "insufficient_evidence": res.insufficient_evidence,
            "requires_validation_before_action": res.requires_validation_before_action,
            "served_claim_ids": res.served_claim_ids,
            "anchorage": [asdict(item) for item in res.anchorage],
            "delta": [asdict(item) for item in res.delta],
            "references": [asdict(item) for item in res.references],
            "validation_prompts": [asdict(vp) for vp in res.validation_prompts],
            "escalated_claim_ids": res.escalated_claim_ids,
            "wrapped_payload": res.wrapped_payload,
        }

    @mcp.tool(name="search_memory")
    def search_memory(
        query: str,
        filters: dict[str, Any] | None = None,
        lane: str = "claims",
        limit: int = 10,
        api_key: str | None = None,
    ) -> list[dict[str, Any]]:
        """Recherche hybride FTS5 + sqlite-vec + RRF (voies `claims` ou `passages`, zéro LLM)."""
        _resolve_actor(api_key)
        f = filters or {}
        search_filters = SearchFilters(
            voice=f.get("voice"),
            box_id=f.get("box_id"),
            scope=f.get("scope"),
            claim_type=f.get("claim_type"),
            review_state=f.get("review_state"),
            epistemic_class=f.get("epistemic_class"),
            include_refuted=bool(f.get("include_refuted", False)),
            valid_at=f.get("valid_at"),
        )
        target_store, _box = service._get_store_for_box(search_filters.box_id)
        if lane not in ("claims", "passages"):
            raise ValueError("lane doit valoir 'claims' ou 'passages'.")
        hits = hybrid_search_memory(
            target_store.db,
            query,
            active_embedder,
            filters=search_filters,
            lane=lane,  # type: ignore[arg-type]
            limit=max(1, min(limit, 50)),
        )
        return [asdict(h) for h in hits]

    @mcp.tool(name="get_concept_neighborhood")
    def get_concept_neighborhood(
        concept: str,
        depth: int = 2,
        box_id: str | None = None,
        api_key: str | None = None,
    ) -> dict[str, Any]:
        """Traversée NetworkX du voisinage d'un concept (prérequis, relations, liens)."""
        _resolve_actor(api_key)
        return service.get_concept_neighborhood(concept, depth=depth, box_id=box_id)

    @mcp.tool(name="capture_raw")
    def capture_raw(
        content: str,
        source_type: str = SourceType.AGENT_REPORT.value,
        box_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        api_key: str | None = None,
    ) -> dict[str, Any]:
        """Capture soumise par un agent : force `voice='augmented'` et `trust_tier='agent_submitted'`."""
        actor = _resolve_actor(api_key)
        src_type = SourceType(source_type)
        source, segments, frozen = service.capture_raw_by_agent(
            content,
            source_type=src_type,
            actor_id=actor.actor_id,
            box_id=box_id,
            metadata=metadata,
        )
        return {
            "source_id": source.source_id,
            "file_path": frozen.relative_path,
            "sha256_hash": source.sha256_hash,
            "trust_tier": source.trust_tier.value,
            "segments": [
                {
                    "segment_id": seg.segment_id,
                    "origin_kind": seg.origin_kind.value,
                    "voice": seg.voice.value,
                    "char_start": seg.char_start,
                    "char_end": seg.char_end,
                }
                for seg in segments
            ],
        }

    @mcp.tool(name="fetch_source")
    def fetch_source(
        url: str,
        box_id: str | None = None,
        source_type: str = SourceType.WEB_CLIP.value,
        api_key: str | None = None,
    ) -> dict[str, Any]:
        """Téléchargement serveur durci anti-SSRF (épinglage IP, pas de plages privées/CGNAT, 5 Mo max)."""
        actor = _resolve_actor(api_key)
        res = pipeline_fetch_source(
            service,
            url,
            actor_id=actor.actor_id,
            box_id=box_id,
            source_type=SourceType(source_type),
        )
        return {
            "source_id": res.source.source_id,
            "requested_url": res.requested_url,
            "final_url": res.final_url,
            "resolved_ip": res.resolved_ip,
            "trust_tier": res.source.trust_tier.value,
            "file_path": res.frozen.relative_path,
            "segment_ids": [s.segment_id for s in res.segments],
        }

    @mcp.tool(name="propose_claim")
    def propose_claim(
        claim_text: str,
        claim_type: str,
        source_id: str,
        segment_id: str,
        evidence_quote: str,
        box_id: str | None = None,
        scope: str = ClaimScope.BOX_LOCAL.value,
        epistemic_mode: str = EpistemicMode.ASSERTED.value,
        attribution: str | None = None,
        qualifier: str | None = None,
        api_key: str | None = None,
    ) -> dict[str, Any]:
        """Seule porte d'écriture sémantique agent : citation exacte dans 1 segment L0, jamais auto-validée."""
        actor = _resolve_actor(api_key)
        target_store, box_row = service._get_store_for_box(box_id)
        with target_store.db.session() as session:
            seg_row = session.execute(
                select(SourceSegmentRow).where(
                    SourceSegmentRow.segment_id == segment_id,
                    SourceSegmentRow.source_id == source_id,
                )
            ).scalars().first()
        if seg_row is None:
            raise OntologyViolationError("Segment introuvable pour ce source_id.")

        segment = SourceSegment(
            segment_id=seg_row.segment_id,
            source_id=seg_row.source_id,
            seg_index=seg_row.seg_index,
            char_start=seg_row.char_start,
            char_end=seg_row.char_end,
            speaker=SegmentSpeaker(seg_row.speaker),
            origin_kind=SegmentOriginKind(seg_row.origin_kind),
            voice=AuthorVoice(seg_row.voice),
            parser_version=seg_row.parser_version,
        )
        author_ref = (
            actor.actor_id
            if actor.actor_id.startswith(("mcp:", "agent:"))
            else f"source:{source_id}"
        )
        claim, evidence = service.propose_claim_from_segment(
            claim_text=claim_text,
            claim_type=ClaimType(claim_type),
            source_id=source_id,
            segment=segment,
            evidence_quote=evidence_quote,
            actor_id=actor.actor_id,
            author_ref=author_ref,
            box_id=box_id,
            scope=ClaimScope(scope),
            epistemic_mode=EpistemicMode(epistemic_mode),
            attribution=attribution,
            qualifier=qualifier,
            epistemic_class=EpistemicClass.EXPLORATORY,
        )
        service.index_claim(
            claim.claim_id,
            active_embedder,
            box_id=box_row.box_id if box_row else None,
        )
        return {
            "claim_id": claim.claim_id,
            "evidence_id": evidence.evidence_id,
            "voice": claim.voice.value,
            "review_state": claim.review_state.value,
            "epistemic_class": claim.epistemic_class.value,
            "domain_sensitivity": claim.domain_sensitivity.value,
        }

    @mcp.tool(name="report_usage")
    def report_usage(
        assembly_id: str,
        cited_claim_ids: list[str],
        outcome: str | None = None,
        box_id: str | None = None,
        api_key: str | None = None,
    ) -> dict[str, Any]:
        """Enregistre les citations utiles vérifiées contre `assembly_id` (anti-inflation)."""
        actor = _resolve_actor(api_key)
        return service.report_usage(
            assembly_id=assembly_id,
            cited_claim_ids=cited_claim_ids,
            actor_id=actor.actor_id,
            outcome=outcome,
            box_id=box_id,
        )

    @mcp.tool(name="flag_for_review")
    def flag_for_review(
        item_id: str,
        reason: str,
        item_type: str = "claim_review",
        box_id: str | None = None,
        api_key: str | None = None,
    ) -> dict[str, Any]:
        """Pousse un claim ou une tension au digest quotidien pour revue humaine."""
        actor = _resolve_actor(api_key)
        ditem = service.flag_for_review(
            item_id,
            reason=reason,
            actor_id=actor.actor_id,
            item_type=item_type,
            box_id=box_id,
        )
        return {
            "item_id": ditem.item_id,
            "item_type": ditem.item_type,
            "ref_id": ditem.ref_id,
            "status": ditem.status.value,
        }

    @mcp.tool(name="get_daily_digest")
    def get_daily_digest(
        limit: int = 20,
        box_id: str | None = None,
        api_key: str | None = None,
    ) -> list[dict[str, Any]]:
        """Lecture seule de la file priorisée des décisions en attente."""
        _resolve_actor(api_key)
        return service.get_daily_digest(limit=limit, box_id=box_id)

    @mcp.tool(name="propose_box")
    def propose_box(
        slug: str,
        rationale: str,
        display_name: str | None = None,
        volatility_tier: str = VolatilityTier.SLOW_MOVING.value,
        api_key: str | None = None,
    ) -> dict[str, Any]:
        """Propose une nouvelle Box (`status='proposed'`) sans jamais l'appliquer."""
        actor = _resolve_actor(api_key)
        box = service.propose_box(
            slug=slug,
            rationale=rationale,
            actor_id=actor.actor_id,
            display_name=display_name,
            volatility_tier=VolatilityTier(volatility_tier),
        )
        return {
            "box_id": box.box_id,
            "slug": box.slug,
            "status": box.status.value,
            "volatility_tier": box.volatility_tier.value,
        }

    return mcp
