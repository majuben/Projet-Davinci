"""Adaptateur fin CLI Typer (`brain capture | import | sleep | ask`, §9 & §10.2)."""

import json
from datetime import datetime
from pathlib import Path
from typing import Annotated

import typer
from sqlalchemy import select

from brain.config import BrainSettings, get_settings
from brain.core.service import BrainService
from brain.domain.ontology import (
    BoxStatus,
    CaptureChannel,
    DomainSensitivity,
    SourceType,
)
from brain.hooks.claude_code import ingest_claude_code_session
from brain.pipelines.ingestion import fetch_source, import_local
from brain.pipelines.llm_gateway import LiteLLMGateway
from brain.pipelines.sleep import run_sleep
from brain.retrieval.embedder import DeterministicHashEmbedder, Embedder, FastEmbedder
from brain.storage.backup import create_backup, restore_backup
from brain.storage.database import BoxRow

app = typer.Typer(
    name="brain",
    help="Second Brain Core (Partie 1) — Mémoire personnelle immuable & locale.",
    no_args_is_help=True,
)


def _format_local_time(utc_iso: str) -> str:
    """Convertit un horodatage ISO-8601 UTC (`...Z`) en heure locale système uniquement à l'affichage."""
    dt = datetime.fromisoformat(utc_iso)
    return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def _resolve_embedder(settings: BrainSettings, *, use_hash: bool) -> Embedder:
    if use_hash:
        return DeterministicHashEmbedder(dim=128)
    return FastEmbedder(model_name=settings.embedding_model, dim=settings.embedding_dim)


def _resolve_box_id(
    service: BrainService,
    slug: str | None,
    *,
    create_if_missing: bool = False,
    is_sensitive: bool = False,
) -> str | None:
    if slug is None:
        return None
    with service.db.session() as session:
        row = session.execute(select(BoxRow).where(BoxRow.slug == slug)).scalars().first()
    if row is not None:
        return row.box_id
    if not create_if_missing:
        raise typer.BadParameter(f"Box '{slug}' introuvable.")
    box = service.create_box(
        slug=slug,
        display_name=slug,
        actor_id="user:cli",
        status=BoxStatus.ACTIVE,
        is_sensitive=is_sensitive,
    )
    return box.box_id


@app.command("capture")
def capture_cmd(
    content: Annotated[str, typer.Argument(help="Texte brut à capturer verbatim.")],
    box: Annotated[str | None, typer.Option("--box", help="Slug de la Box cible.")] = None,
    sensitive: Annotated[
        bool, typer.Option("--sensitive", help="Marque la source/box comme sensible.")
    ] = False,
    external_paste: Annotated[
        bool,
        typer.Option("--paste", help="Marque le contenu comme collage externe (voix augmented)."),
    ] = False,
) -> None:
    """Capture une note brute (zéro LLM), la normalise NFC/LF et la fige en L0."""
    settings = get_settings()
    svc = BrainService(settings)
    try:
        svc.ensure_default_actors()
        box_id = _resolve_box_id(svc, box, create_if_missing=True, is_sensitive=sensitive)
        sens = DomainSensitivity.SENSITIVE if sensitive else DomainSensitivity.NORMAL
        source, segs, frozen = svc.capture_and_freeze(
            content,
            source_type=SourceType.USER_NOTE,
            capture_channel=CaptureChannel.CLI,
            actor_id="user:cli",
            box_id=box_id,
            sensitivity_level=sens,
            contains_external_paste=external_paste,
        )
        typer.echo(
            f"Capturé L0 : {frozen.full_path} (source_id={source.source_id}, "
            f"segments={len(segs)}, sha256={source.sha256_hash[:12]}..., "
            f"heure={_format_local_time(source.captured_at.isoformat())})"
        )
    finally:
        svc.close()


@app.command("import")
def import_cmd(
    file_path: Annotated[Path, typer.Argument(help="Fichier local (.md, .txt, .pdf) à importer.")],
    box: Annotated[str | None, typer.Option("--box", help="Slug de la Box cible.")] = None,
    source_type: Annotated[
        SourceType | None,
        typer.Option("--type", help="Type de source (ex: book_chapter, peer_reviewed)."),
    ] = None,
    sensitive: Annotated[
        bool, typer.Option("--sensitive", help="Marque la source comme sensible.")
    ] = False,
) -> None:
    """Importe un document local (MD/TXT/PDF) avec archivage binaire dans attachments/."""
    settings = get_settings()
    svc = BrainService(settings)
    try:
        svc.ensure_default_actors()
        box_id = _resolve_box_id(svc, box, create_if_missing=True, is_sensitive=sensitive)
        sens = DomainSensitivity.SENSITIVE if sensitive else DomainSensitivity.NORMAL
        res = import_local(
            svc,
            file_path,
            actor_id="user:cli",
            box_id=box_id,
            source_type=source_type,
            sensitivity_level=sens,
        )
        typer.echo(
            f"Importé : {res.frozen.full_path} (source_id={res.source.source_id}, "
            f"policy={res.source.extraction_policy.value}, trust={res.source.trust_tier.value})"
        )
    finally:
        svc.close()


@app.command("fetch")
def fetch_cmd(
    url: Annotated[str, typer.Argument(help="URL HTTP/HTTPS publique à capturer (durci SSRF).")],
    box: Annotated[str | None, typer.Option("--box", help="Slug de la Box cible.")] = None,
    source_type: Annotated[
        SourceType,
        typer.Option("--type", help="Type de source (défaut: web_clip)."),
    ] = SourceType.WEB_CLIP,
    sensitive: Annotated[
        bool, typer.Option("--sensitive", help="Marque la source comme sensible.")
    ] = False,
) -> None:
    """Télécharge une source web côté serveur sous garde-fou SSRF et la fige en L0."""
    settings = get_settings()
    svc = BrainService(settings)
    try:
        svc.ensure_default_actors()
        box_id = _resolve_box_id(svc, box, create_if_missing=True, is_sensitive=sensitive)
        sens = DomainSensitivity.SENSITIVE if sensitive else DomainSensitivity.NORMAL
        res = fetch_source(
            svc,
            url,
            actor_id="user:cli",
            box_id=box_id,
            source_type=source_type,
            sensitivity_level=sens,
        )
        typer.echo(
            f"Téléchargé L0 : {res.frozen.full_path} (source_id={res.source.source_id}, "
            f"ip={res.resolved_ip}, trust={res.source.trust_tier.value})"
        )
    finally:
        svc.close()


@app.command("sleep")
def sleep_cmd(
    box: Annotated[str | None, typer.Option("--box", help="Limiter le Sleep à une Box.")] = None,
    max_claims: Annotated[
        int | None, typer.Option("--max-claims", help="Plafond de claims.")
    ] = None,
    hash_embedder: Annotated[
        bool,
        typer.Option("--hash-embedder", help="Utilise l'embedder hash déterministe (hors ligne)."),
    ] = False,
    dry_llm: Annotated[
        bool,
        typer.Option(
            "--dry-llm", help="N'appelle aucun LLM (chunking & indexation passages uniquement)."
        ),
    ] = False,
) -> None:
    """Exécute la consolidation Sleep (étapes 1 à 6 : L0, chunks, extraction, citation & NLI)."""
    settings = get_settings()
    svc = BrainService(settings)
    try:
        svc.ensure_default_actors()
        box_id = _resolve_box_id(svc, box, create_if_missing=False)
        embedder = _resolve_embedder(settings, use_hash=hash_embedder)
        gateway = _NoOpGateway(settings) if dry_llm else LiteLLMGateway(settings)
        report = run_sleep(
            svc,
            gateway=gateway,
            embedder=embedder,
            box_id=box_id,
            max_claims=max_claims,
        )
        typer.echo(
            f"Sleep terminé : frozen={report.frozen_from_inbox}, "
            f"chunked={report.chunked_sources}, extracted={report.extracted_sources}, "
            f"passages_only={report.skipped_passages_only}, claims={report.proposed_claims}, "
            f"nli_ok={report.nli_verified_claims}, nli_rej={report.nli_rejected_claims}, "
            f"retries={report.quote_retries}, garbage={len(report.rejected_garbage)}"
        )
    finally:
        svc.close()


@app.command("ask")
def ask_cmd(
    query: Annotated[
        str, typer.Argument(help="Question ou sujet pour assembler la Mémoire de Travail.")
    ],
    box: Annotated[str | None, typer.Option("--box", help="Slug de la Box active.")] = None,
    budget: Annotated[
        int | None, typer.Option("--budget", help="Budget de tokens Niveau 1.")
    ] = None,
    hash_embedder: Annotated[
        bool,
        typer.Option("--hash-embedder", help="Utilise l'embedder hash déterministe (hors ligne)."),
    ] = False,
    as_json: Annotated[
        bool, typer.Option("--json", help="Affiche la sortie structurée JSON.")
    ] = False,
) -> None:
    """Assemble la Mémoire de Travail Niveau 1 (3 canaux, zéro LLM)."""
    settings = get_settings()
    svc = BrainService(settings)
    try:
        svc.ensure_default_actors()
        box_id = _resolve_box_id(svc, box, create_if_missing=False)
        embedder = _resolve_embedder(settings, use_hash=hash_embedder)
        res = svc.assemble_working_memory(
            query,
            embedder,
            active_box_id=box_id,
            token_budget=budget,
        )
        if as_json:
            typer.echo(
                json.dumps(
                    {
                        "assembly_id": res.assembly_id,
                        "assembled_at_local": _format_local_time(res.assembled_at),
                        "insufficient_evidence": res.insufficient_evidence,
                        "requires_validation_before_action": res.requires_validation_before_action,
                        "anchorage_count": len(res.anchorage),
                        "delta_count": len(res.delta),
                        "references_count": len(res.references),
                        "validation_prompts": [vp.claim_id for vp in res.validation_prompts],
                        "escalated_claim_ids": res.escalated_claim_ids,
                        "wrapped_payload": res.wrapped_payload,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return

        typer.echo(
            f"[{_format_local_time(res.assembled_at)}] assembly_id={res.assembly_id} "
            f"| insufficient_evidence={res.insufficient_evidence} "
            f"| tokens~{res.token_estimate}"
        )
        typer.echo(res.wrapped_payload)
    finally:
        svc.close()


@app.command("bind-box")
def bind_box_cmd(
    slug: Annotated[str, typer.Argument(help="Slug de la Box à lier.")],
    binding_value: Annotated[str, typer.Argument(help="Chemin du dépôt ou identifiant de liaison.")],
    binding_type: Annotated[
        str,
        typer.Option("--type", help="Type de liaison (repo_path, telegram_thread, cli_default)."),
    ] = "repo_path",
    sensitive: Annotated[
        bool, typer.Option("--sensitive", help="Si création auto de Box, marque la Box sensible.")
    ] = False,
) -> None:
    """Lie un dépôt ou canal à une Box dans `box_bindings`."""
    settings = get_settings()
    svc = BrainService(settings)
    try:
        svc.ensure_default_actors()
        box_id = _resolve_box_id(svc, slug, create_if_missing=True, is_sensitive=sensitive)
        assert box_id is not None
        svc.bind_box(
            box_id,
            binding_type=binding_type,
            binding_value=binding_value,
            actor_id="user:cli",
        )
        typer.echo(f"Box '{slug}' liée ({binding_type}={binding_value}).")
    finally:
        svc.close()


@app.command("hook-claude")
def hook_claude_cmd(
    transcript_path: Annotated[
        Path, typer.Argument(help="Chemin vers le transcript JSONL Claude Code.")
    ],
    box: Annotated[str | None, typer.Option("--box", help="Slug explicite de la Box.")] = None,
    repo_path: Annotated[
        Path | None, typer.Option("--repo", help="Chemin du dépôt Git pour résolution box_bindings.")
    ] = None,
    sensitive: Annotated[
        bool, typer.Option("--sensitive", help="Marque la session comme sensible.")
    ] = False,
) -> None:
    """Capture un transcript JSONL Claude Code (0 LLM, `content[]` + rédaction secrets)."""
    settings = get_settings()
    svc = BrainService(settings)
    try:
        svc.ensure_default_actors(include_hook=True)
        box_id = _resolve_box_id(svc, box, create_if_missing=True, is_sensitive=sensitive)
        sens = DomainSensitivity.SENSITIVE if sensitive else DomainSensitivity.NORMAL
        res = ingest_claude_code_session(
            svc,
            transcript_path,
            box_id=box_id,
            repo_path=repo_path,
            sensitivity_level=sens,
        )
        if res.deduplicated:
            typer.echo(f"Session déjà à jour : source_id={res.source.source_id}")
        else:
            typer.echo(
                f"Hook Claude Code figé L0 : source_id={res.source.source_id}, "
                f"segments={len(res.segments)}, user={res.parsed.user_turn_count}, "
                f"assistant={res.parsed.assistant_turn_count}, tool_result={res.parsed.tool_result_count}, "
                f"commit={res.git_commit or 'none'}"
            )
    finally:
        svc.close()


@app.command("backup")
def backup_cmd(
    destination: Annotated[Path, typer.Argument(help="Répertoire cible de la sauvegarde.")],
    vacuum: Annotated[
        bool, typer.Option("--vacuum", help="Utilise SQLite `VACUUM INTO` au lieu de `.backup()`.")
    ] = False,
) -> None:
    """Sauvegarde atomique de `brain.db`, des silos sensibles `box_*.sqlite` et du Vault."""
    settings = get_settings()
    manifest = create_backup(settings, destination, use_vacuum=vacuum)
    typer.echo(
        f"Sauvegarde OK ({manifest.method}) -> {manifest.backup_dir} "
        f"| silos={len(manifest.sensitive_silos)}, vault_files={manifest.vault_file_count}"
    )


@app.command("restore")
def restore_cmd(
    backup_dir: Annotated[Path, typer.Argument(help="Répertoire contenant `manifest.json`.")],
) -> None:
    """Restaure une sauvegarde et vérifie `PRAGMA integrity_check` sur chaque base."""
    settings = get_settings()
    report = restore_backup(backup_dir, settings, verify_integrity=True)
    typer.echo(
        f"Restauration OK -> {report.restored_db_path} "
        f"| silos={len(report.restored_silos)}, integrity_ok={report.integrity_ok}"
    )


@app.command("mcp")
def mcp_cmd(
    actor_id: Annotated[
        str | None,
        typer.Option("--actor", help="Acteur MCP par défaut (session locale stdio)."),
    ] = None,
    transport: Annotated[
        str, typer.Option("--transport", help="Transport FastMCP (stdio, streamable-http).")
    ] = "stdio",
    hash_embedder: Annotated[
        bool,
        typer.Option("--hash-embedder", help="Utilise l'embedder hash déterministe."),
    ] = False,
) -> None:
    """Démarre le serveur FastMCP (§7.1) au-dessus de `BrainService`."""
    from brain.interfaces.mcp_server import create_mcp_server

    settings = get_settings()
    svc = BrainService(settings)
    try:
        svc.ensure_default_actors()
        emb = _resolve_embedder(settings, use_hash=hash_embedder)
        mcp = create_mcp_server(svc, embedder=emb, default_actor_id=actor_id)
        mcp.run(transport=transport)  # type: ignore[arg-type]
    finally:
        svc.close()


@app.command("serve-api")
def serve_api_cmd(
    host: Annotated[str, typer.Option("--host", help="Adresse d'écoute locale.")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", help="Port TCP d'écoute.")] = 8765,
) -> None:
    """Démarre l'API REST FastAPI du canal humain (strictement hors MCP, §7.2)."""
    import uvicorn

    from brain.interfaces.api import create_human_api

    settings = get_settings()
    svc = BrainService(settings)
    try:
        svc.ensure_default_actors()
        api = create_human_api(svc)
        uvicorn.run(api, host=host, port=port)
    finally:
        svc.close()


class _NoOpGateway:
    """Passerelle neutre pour `brain sleep --dry-llm` (zéro appel LLM)."""

    def __init__(self, settings: BrainSettings) -> None:
        self.settings = settings
        self.spent_usd = 0.0

    def extract_claims(self, **_kwargs):
        from brain.domain.ontology import DomainSensitivity
        from brain.pipelines.llm_gateway import EXTRACTION_PROMPT_VERSION, ExtractionCallResult

        return ExtractionCallResult(
            candidates=[],
            model_id="noop",
            prompt_version=EXTRACTION_PROMPT_VERSION,
            sensitivity_route=DomainSensitivity.NORMAL,
            tokens_in=0,
            tokens_out=0,
            tokens_cached=0,
            cost_usd=0.0,
        )
