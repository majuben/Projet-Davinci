"""Tests Étape 3.3 : Serveur FastMCP (§7.1), `report_usage` anti-inflation & Canal humain FastAPI (§7.2)."""

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from fastmcp import Client
from fastmcp.exceptions import ToolError

from brain.config import BrainSettings
from brain.core import BrainService
from brain.domain import (
    Actor,
    ActorKind,
    CaptureChannel,
    ClaimType,
    Concept,
    ConceptRelation,
    ConceptStatus,
    EventType,
    Relation,
    RelationType,
    ReviewState,
    SourceType,
    TensionKind,
    TensionStatus,
)
from brain.interfaces import create_human_api, create_mcp_server
from brain.retrieval import DeterministicHashEmbedder
from brain.security import hash_api_key, issue_client_key
from brain.storage import (
    BoxRow,
    ClaimRow,
    ClaimUsageRow,
    DigestItemRow,
    RelationRow,
    SourceRow,
)


def _setup_service(tmp_path: Path) -> BrainService:
    settings = BrainSettings(
        _env_file=None,
        data_dir=tmp_path / "data",
        vault_dir=tmp_path / "vault",
        vault_sensitive_dir=tmp_path / "vault-sensitive",
        db_path=tmp_path / "data" / "brain.db",
        vault_git_auto_commit=False,
    )
    svc = BrainService(settings)
    svc.ensure_default_actors()
    return svc


def test_mcp_client_tools_contract_anti_self_citation_and_report_usage_inflation(tmp_path: Path):
    svc = _setup_service(tmp_path)
    embedder = DeterministicHashEmbedder(dim=64)

    # Profil noyau + sous-profil sensible (`health.md`)
    self_dir = svc.vault.vault_dir / "self"
    self_dir.mkdir(parents=True, exist_ok=True)
    (self_dir / "profile.md").write_text("Profil noyau : Achraf.", encoding="utf-8")
    (self_dir / "health.md").write_text("Sous-profil santé confidentiel.", encoding="utf-8")

    # Clé API pour le client MCP
    _actor_mcp, mcp_key = issue_client_key(
        svc.store, actor_id="mcp:claude", actor_kind=ActorKind.MCP_CLIENT, by_actor_id="user:cli"
    )

    # Claim utilisateur + claim non servi pour tester anti-inflation `report_usage`
    src_u, segs_u, _ = svc.capture_and_freeze(
        "SQLite WAL est notre choix principal de stockage.",
        source_type=SourceType.USER_NOTE,
        capture_channel=CaptureChannel.CLI,
        actor_id="user:cli",
    )
    claim_served, _ = svc.propose_claim_from_segment(
        claim_text="SQLite WAL est notre choix principal de stockage.",
        claim_type=ClaimType.DECISION,
        source_id=src_u.source_id,
        segment=segs_u[0],
        evidence_quote="SQLite WAL est notre choix principal de stockage.",
        actor_id="user:cli",
        author_ref="user",
    )
    svc.index_claim(claim_served.claim_id, embedder)

    src_other, segs_other, _ = svc.capture_and_freeze(
        "Note culinaire sur le tajine citron.",
        source_type=SourceType.USER_NOTE,
        capture_channel=CaptureChannel.CLI,
        actor_id="user:cli",
    )
    claim_unserved, _ = svc.propose_claim_from_segment(
        claim_text="Note culinaire sur le tajine citron.",
        claim_type=ClaimType.FACT,
        source_id=src_other.source_id,
        segment=segs_other[0],
        evidence_quote="Note culinaire sur le tajine citron.",
        actor_id="user:cli",
        author_ref="user",
    )
    svc.index_claim(claim_unserved.claim_id, embedder)

    # Petit graphe de concepts pour `get_concept_neighborhood`
    c_wal = Concept(canonical_name="WAL", status=ConceptStatus.VALIDATED)
    c_sqlite = Concept(canonical_name="SQLite", status=ConceptStatus.VALIDATED)
    svc.store.propose_concept(c_wal, actor_id="user:cli", claim_ids=[claim_served.claim_id])
    svc.store.propose_concept(c_sqlite, actor_id="user:cli")
    svc.store.propose_concept_relation(
        ConceptRelation(
            from_concept_id=c_wal.concept_id,
            to_concept_id=c_sqlite.concept_id,
            relation_type="part_of",
            status=ConceptStatus.VALIDATED,
        ),
        actor_id="user:cli",
    )

    mcp = create_mcp_server(svc, embedder=embedder)

    async def _run_mcp_flow():
        async with Client(mcp) as client:
            tools = await client.list_tools()
            names = {t.name for t in tools}
            assert {
                "get_profile",
                "assemble_working_memory",
                "search_memory",
                "get_concept_neighborhood",
                "capture_raw",
                "fetch_source",
                "propose_claim",
                "report_usage",
                "flag_for_review",
                "get_daily_digest",
                "propose_box",
            }.issubset(names)
            # Aucun outil de validation humaine exposé sur MCP (§7.2)
            assert "resolve_validation" not in names
            assert "validate_claim" not in names
            assert "purge_sensitive_box" not in names

            # 1. `get_profile` : health.md absent par défaut, présent uniquement sur demande explicite
            prof_default = (await client.call_tool("get_profile", {"api_key": mcp_key})).data
            assert "Achraf" in prof_default["identity"]
            assert prof_default["domains"] == {}
            prof_health = (
                await client.call_tool(
                    "get_profile", {"domains": ["health"], "api_key": mcp_key}
                )
            ).data
            assert "confidentiel" in prof_health["domains"]["health"]

            # 2. `capture_raw` refuse tout argument falsifié `voice="user"` et force `agent_submitted` + `augmented`
            with pytest.raises(ToolError):
                await client.call_tool(
                    "capture_raw",
                    {"content": "test", "voice": "user", "api_key": mcp_key},
                )

            cap_res = (
                await client.call_tool(
                    "capture_raw",
                    {
                        "content": "Un article recommande PostgreSQL pour les gros volumes.",
                        "api_key": mcp_key,
                    },
                )
            ).data
            assert cap_res["trust_tier"] == "agent_submitted"
            assert all(s["voice"] == "augmented" for s in cap_res["segments"])

            # 3. `propose_claim` crée un claim `exploratory` + `unreviewed` + `augmented`
            prop_res = (
                await client.call_tool(
                    "propose_claim",
                    {
                        "claim_text": "PostgreSQL est recommandé pour les gros volumes.",
                        "claim_type": "fact",
                        "source_id": cap_res["source_id"],
                        "segment_id": cap_res["segments"][0]["segment_id"],
                        "evidence_quote": "Un article recommande PostgreSQL pour les gros volumes.",
                        "api_key": mcp_key,
                    },
                )
            ).data
            assert prop_res["voice"] == "augmented"
            assert prop_res["review_state"] == "unreviewed"
            assert prop_res["epistemic_class"] == "exploratory"

            # 4. `get_concept_neighborhood` NetworkX + `search_memory`
            neigh = (
                await client.call_tool(
                    "get_concept_neighborhood",
                    {"concept": "WAL", "depth": 1, "api_key": mcp_key},
                )
            ).data
            assert neigh["found"] is True
            assert {n["canonical_name"] for n in neigh["nodes"]} == {"WAL", "SQLite"}

            search_hits = (
                await client.call_tool(
                    "search_memory",
                    {"query": "SQLite WAL stockage", "api_key": mcp_key},
                )
            ).data
            assert any(h["claim_id"] == claim_served.claim_id for h in search_hits)

            # 5. `assemble_working_memory` + `report_usage` anti-inflation
            wm = (
                await client.call_tool(
                    "assemble_working_memory",
                    {"query": "SQLite WAL stockage", "api_key": mcp_key},
                )
            ).data
            assembly_id = wm["assembly_id"]
            assert claim_served.claim_id in wm["served_claim_ids"]

            # 1er appel valide -> cited_count = 1
            rep1 = (
                await client.call_tool(
                    "report_usage",
                    {
                        "assembly_id": assembly_id,
                        "cited_claim_ids": [claim_served.claim_id, claim_served.claim_id],
                        "api_key": mcp_key,
                    },
                )
            ).data
            assert rep1["recorded_claim_ids"] == [claim_served.claim_id]

            # 2e appel identique -> dédoublonné (zéro inflation)
            rep2 = (
                await client.call_tool(
                    "report_usage",
                    {
                        "assembly_id": assembly_id,
                        "cited_claim_ids": [claim_served.claim_id],
                        "api_key": mcp_key,
                    },
                )
            ).data
            assert rep2["recorded_claim_ids"] == []
            assert rep2["deduplicated_claim_ids"] == [claim_served.claim_id]

            # Faux assembly_id ou claim non servi -> bloqué !
            with pytest.raises(ToolError, match="auto-inflation bloquée"):
                await client.call_tool(
                    "report_usage",
                    {
                        "assembly_id": "forged-assembly-id",
                        "cited_claim_ids": [claim_served.claim_id],
                        "api_key": mcp_key,
                    },
                )
            with pytest.raises(ToolError, match="auto-inflation bloquée"):
                await client.call_tool(
                    "report_usage",
                    {
                        "assembly_id": assembly_id,
                        "cited_claim_ids": [claim_unserved.claim_id],
                        "api_key": mcp_key,
                    },
                )

            # 6. `fetch_source` SSRF bloqué via MCP
            with pytest.raises(ToolError, match="SSRF|interdit"):
                await client.call_tool(
                    "fetch_source",
                    {"url": "http://127.0.0.1/admin", "api_key": mcp_key},
                )

            # 7. `flag_for_review`, `propose_box`, `get_daily_digest`
            await client.call_tool(
                "flag_for_review",
                {
                    "item_id": prop_res["claim_id"],
                    "reason": "À vérifier",
                    "api_key": mcp_key,
                },
            )
            pbox = (
                await client.call_tool(
                    "propose_box",
                    {
                        "slug": "infra-db",
                        "rationale": "Centraliser les décisions DB",
                        "api_key": mcp_key,
                    },
                )
            ).data
            assert pbox["status"] == "proposed"

            digest = (
                await client.call_tool("get_daily_digest", {"api_key": mcp_key})
            ).data
            assert len(digest) >= 2

    asyncio.run(_run_mcp_flow())

    # Vérifie en DB que `cited_count` vaut bien 1 (pas 2 ou 3) et 0 pour `claim_unserved`
    with svc.db.session() as session:
        assert session.get(ClaimUsageRow, claim_served.claim_id).cited_count == 1
        assert session.get(ClaimUsageRow, claim_unserved.claim_id).cited_count == 0
    svc.close()


def test_human_api_rejects_mcp_keys_resolves_validation_and_manages_keys(tmp_path: Path):
    svc = _setup_service(tmp_path)
    human_key = "sb_human_secret_key_for_test_123456"
    svc.register_actor(
        Actor(
            actor_id="human:web",
            actor_kind=ActorKind.HUMAN_CHANNEL,
            may_write_user_voice=True,
            may_resolve=True,
            api_key_hash=hash_api_key(human_key),
        ),
        by_actor_id="user:cli",
    )
    _mcp_actor, mcp_key = issue_client_key(
        svc.store, actor_id="mcp:bot", actor_kind=ActorKind.MCP_CLIENT, by_actor_id="user:cli"
    )

    # Crée un claim `unreviewed` + tension ouverte pour tester `resolve_validation`
    src_u, segs_u, _ = svc.capture_and_freeze(
        "Je préfère le thé vert le matin.",
        source_type=SourceType.USER_NOTE,
        capture_channel=CaptureChannel.CLI,
        actor_id="user:cli",
    )
    claim_u, _ = svc.propose_claim_from_segment(
        claim_text="Je préfère le thé vert le matin.",
        claim_type=ClaimType.PREFERENCE,
        source_id=src_u.source_id,
        segment=segs_u[0],
        evidence_quote="Je préfère le thé vert le matin.",
        actor_id="user:cli",
        author_ref="user",
    )

    src_m, segs_m, _ = svc.capture_raw_by_agent(
        "Une étude suggère le café noir le matin.",
        actor_id="mcp:bot",
    )
    claim_m, _ = svc.propose_claim_from_segment(
        claim_text="Le café noir est préférable le matin.",
        claim_type=ClaimType.FACT,
        source_id=src_m.source_id,
        segment=segs_m[0],
        evidence_quote="Une étude suggère le café noir le matin.",
        actor_id="mcp:bot",
        author_ref="mcp:bot",
    )
    svc.flag_for_review(claim_m.claim_id, reason="Revue claim", actor_id="mcp:bot")

    rel = Relation(
        from_claim_id=claim_m.claim_id,
        to_claim_id=claim_u.claim_id,
        relation_type=RelationType.CONTRADICTS,
        rationale="Thé vert vs café noir le matin",
        detected_by="sleep_worker",
        is_tension=True,
        tension_kind=TensionKind.DIRECT_CONFLICT,
        tension_status=TensionStatus.OPEN,
    )
    svc.create_relation(rel, actor_id="sleep_worker")

    api = create_human_api(svc)
    client = TestClient(api)

    # 1. /health public
    assert client.get("/health").status_code == 200

    # 2. Sans clé -> 401 ; clé MCP sur canal humain -> 403 Forbidden !
    assert client.post(
        "/validations/resolve",
        json={"item_id": claim_m.claim_id, "decision": "validate"},
    ).status_code == 401

    forged_resp = client.post(
        "/validations/resolve",
        headers={"X-API-Key": mcp_key},
        json={"item_id": claim_m.claim_id, "decision": "validate"},
    )
    assert forged_resp.status_code == 403

    assert (
        client.post(
            "/keys/issue",
            headers={"X-API-Key": mcp_key},
            json={"actor_id": "mcp:rogue", "actor_kind": "human_channel"},
        ).status_code
        == 403
    )

    # 3. Clé humaine valide : résout digest + claim + tension + promotion + émission/révocation clé + backup
    h_headers = {"X-API-Key": human_key}

    digest_before = client.get("/digest", headers=h_headers).json()
    assert len(digest_before) == 1

    r_val = client.post(
        "/validations/resolve",
        headers=h_headers,
        json={"item_id": claim_m.claim_id, "decision": "validate"},
    )
    assert r_val.status_code == 200
    assert r_val.json()["event_type"] == EventType.CLAIM_VALIDATED.value

    digest_after = client.get("/digest", headers=h_headers).json()
    assert digest_after == []

    r_ten = client.post(
        "/validations/resolve",
        headers=h_headers,
        json={"item_id": rel.relation_id, "decision": "keep_user", "rationale": "Choix personnel"},
    )
    assert r_ten.status_code == 200

    # Création + purge box sensible via API humaine
    r_box = client.post(
        "/boxes",
        headers=h_headers,
        json={"action": "create", "slug": "hr-secret", "is_sensitive": True},
    )
    assert r_box.status_code == 200
    box_id = r_box.json()["box_id"]

    r_purge = client.post(f"/boxes/{box_id}/purge", headers=h_headers)
    assert r_purge.status_code == 200 and r_purge.json()["status"] == "purged"

    # Révocation clé MCP -> 401 immédiat ensuite
    r_rev = client.post(
        "/keys/revoke",
        headers=h_headers,
        json={"target_actor_id": "mcp:bot"},
    )
    assert r_rev.status_code == 200
    assert (
        client.post(
            "/validations/resolve",
            headers={"X-API-Key": mcp_key},
            json={"item_id": claim_m.claim_id, "decision": "validate"},
        ).status_code
        == 401
    )

    # Backup via API humaine
    r_bak = client.post(
        "/backup",
        headers=h_headers,
        json={"destination": str(tmp_path / "api_bak")},
    )
    assert r_bak.status_code == 200
    assert (tmp_path / "api_bak" / "manifest.json").is_file()

    with svc.db.session() as session:
        assert session.get(ClaimRow, claim_m.claim_id).review_state == ReviewState.VALIDATED.value
        assert session.get(RelationRow, rel.relation_id).tension_status == "resolved_keep_user"
        assert session.get(DigestItemRow, f"flag_claim_review_{claim_m.claim_id}").status == "decided"
        assert session.get(BoxRow, box_id).status == "purged"
        assert session.query(SourceRow).count() == 2

    svc.close()
