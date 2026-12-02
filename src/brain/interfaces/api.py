"""API REST FastAPI du canal humain (v1.2.1 §7.2) — strictement hors MCP (`may_resolve=1`)."""

from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from brain.core.service import BrainService
from brain.domain.ontology import (
    ActorKind,
    BoxStatus,
    DomainSensitivity,
    ExtractionPolicy,
    OntologyViolationError,
    SourceType,
    VolatilityTier,
)
from brain.domain.state_machine import assert_actor_may_resolve
from brain.pipelines.ingestion import IngestionError, import_local
from brain.security.auth import (
    AuthenticationError,
    authenticate_api_key,
    issue_client_key,
    revoke_client_key,
)
from brain.security.secrets_scanner import SecretDetectedError
from brain.storage.backup import BackupError, create_backup
from brain.storage.database import ActorRow
from brain.storage.event_store import EventStoreError


class ResolveValidationRequest(BaseModel):
    item_id: str = Field(min_length=1)
    decision: str = Field(min_length=1)
    rationale: str | None = None
    box_id: str | None = None
    snoozed_until: datetime | None = None


class ApplyBoxRequest(BaseModel):
    action: str = Field(pattern="^(create|cool|archive)$")
    slug: str = Field(min_length=1)
    display_name: str | None = None
    is_sensitive: bool = False
    volatility_tier: VolatilityTier = VolatilityTier.SLOW_MOVING
    box_id: str | None = None


class ImportLocalRequest(BaseModel):
    path: str = Field(min_length=1)
    box_id: str | None = None
    source_type: SourceType | None = None
    sensitivity_level: DomainSensitivity = DomainSensitivity.NORMAL
    extraction_policy: ExtractionPolicy | None = None


class IssueKeyRequest(BaseModel):
    actor_id: str = Field(min_length=1)
    actor_kind: ActorKind = ActorKind.MCP_CLIENT


class RevokeKeyRequest(BaseModel):
    target_actor_id: str = Field(min_length=1)


class BackupRequest(BaseModel):
    destination: str = Field(min_length=1)
    use_vacuum: bool = False


def create_human_api(service: BrainService) -> FastAPI:
    """Construit l'application FastAPI du canal humain (strictement réservée à `may_resolve=1`)."""
    app = FastAPI(
        title="Second Brain Core — Canal Humain",
        version="1.2.1",
        description="Actions décisionnelles réservées à l'humain (strictement hors MCP).",
    )

    @app.exception_handler(AuthenticationError)
    def _handle_auth_err(_req: Request, exc: AuthenticationError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_401_UNAUTHORIZED, content={"detail": str(exc)})

    @app.exception_handler(OntologyViolationError)
    def _handle_onto_err(_req: Request, exc: OntologyViolationError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_403_FORBIDDEN, content={"detail": str(exc)})

    @app.exception_handler(EventStoreError)
    def _handle_store_err(_req: Request, exc: EventStoreError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": str(exc)})

    @app.exception_handler(IngestionError)
    def _handle_ing_err(_req: Request, exc: IngestionError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"detail": str(exc)})

    @app.exception_handler(SecretDetectedError)
    def _handle_sec_err(_req: Request, exc: SecretDetectedError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"detail": str(exc)})

    @app.exception_handler(BackupError)
    def _handle_bak_err(_req: Request, exc: BackupError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"detail": str(exc)})

    def _require_human_actor(
        x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    ) -> ActorRow:
        if not x_api_key:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="En-tête X-API-Key requis.",
            )
        actor = authenticate_api_key(service.db, x_api_key)
        assert_actor_may_resolve(
            ActorKind(actor.actor_kind),
            bool(actor.may_resolve),
            "human_api",
        )
        return actor

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": "1.2.1"}

    @app.get("/digest")
    def get_digest(
        actor: Annotated[ActorRow, Depends(_require_human_actor)],
        limit: int = 20,
        box_id: str | None = None,
    ) -> list[dict[str, Any]]:
        _ = actor
        return service.get_daily_digest(limit=limit, box_id=box_id)

    @app.post("/validations/resolve")
    def resolve_validation(
        req: ResolveValidationRequest,
        actor: Annotated[ActorRow, Depends(_require_human_actor)],
    ) -> dict[str, Any]:
        ev = service.resolve_validation(
            req.item_id,
            req.decision,
            actor_id=actor.actor_id,
            rationale=req.rationale,
            box_id=req.box_id,
            snoozed_until=req.snoozed_until,
        )
        return {
            "event_id": ev.event_id,
            "event_type": ev.event_type.value,
            "item_id": req.item_id,
            "decision": req.decision,
        }

    @app.post("/boxes")
    def apply_box(
        req: ApplyBoxRequest,
        actor: Annotated[ActorRow, Depends(_require_human_actor)],
    ) -> dict[str, Any]:
        if req.action == "create":
            box = service.create_box(
                slug=req.slug,
                display_name=req.display_name or req.slug,
                actor_id=actor.actor_id,
                status=BoxStatus.ACTIVE,
                is_sensitive=req.is_sensitive,
                volatility_tier=req.volatility_tier,
            )
            return {"box_id": box.box_id, "slug": box.slug, "status": box.status.value}
        if not req.box_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="box_id requis pour 'cool' ou 'archive'.",
            )
        target = BoxStatus.COOLED if req.action == "cool" else BoxStatus.ARCHIVED
        ev = service.store.transition_box(req.box_id, target, actor_id=actor.actor_id)
        return {"event_id": ev.event_id, "box_id": req.box_id, "status": target.value}

    @app.post("/boxes/{box_id}/purge")
    def purge_box(
        box_id: str,
        actor: Annotated[ActorRow, Depends(_require_human_actor)],
    ) -> dict[str, Any]:
        ev = service.purge_sensitive_box(box_id, actor_id=actor.actor_id)
        return {"event_id": ev.event_id, "box_id": box_id, "status": "purged"}

    @app.post("/import")
    def import_document(
        req: ImportLocalRequest,
        actor: Annotated[ActorRow, Depends(_require_human_actor)],
    ) -> dict[str, Any]:
        res = import_local(
            service,
            Path(req.path),
            actor_id=actor.actor_id,
            box_id=req.box_id,
            source_type=req.source_type,
            sensitivity_level=req.sensitivity_level,
            extraction_policy=req.extraction_policy,
        )
        return {
            "source_id": res.source.source_id,
            "file_path": res.frozen.relative_path,
            "trust_tier": res.source.trust_tier.value,
            "extraction_policy": res.source.extraction_policy.value,
        }

    @app.post("/keys/issue")
    def issue_key(
        req: IssueKeyRequest,
        actor: Annotated[ActorRow, Depends(_require_human_actor)],
    ) -> dict[str, Any]:
        issued_actor, raw_key = issue_client_key(
            service.store,
            actor_id=req.actor_id,
            actor_kind=req.actor_kind,
            by_actor_id=actor.actor_id,
        )
        return {
            "actor_id": issued_actor.actor_id,
            "actor_kind": issued_actor.actor_kind.value,
            "api_key": raw_key,
        }

    @app.post("/keys/revoke")
    def revoke_key(
        req: RevokeKeyRequest,
        actor: Annotated[ActorRow, Depends(_require_human_actor)],
    ) -> dict[str, Any]:
        revoke_client_key(
            service.store,
            target_actor_id=req.target_actor_id,
            by_actor_id=actor.actor_id,
        )
        return {"target_actor_id": req.target_actor_id, "revoked": True}

    @app.post("/backup")
    def run_backup(
        req: BackupRequest,
        actor: Annotated[ActorRow, Depends(_require_human_actor)],
    ) -> dict[str, Any]:
        _ = actor
        manifest = create_backup(
            service.settings,
            Path(req.destination),
            use_vacuum=req.use_vacuum,
        )
        return {
            "backup_dir": str(manifest.backup_dir),
            "method": manifest.method,
            "main_db_sha256": manifest.main_db_sha256,
            "sensitive_silos": manifest.sensitive_silos,
        }

    return app
