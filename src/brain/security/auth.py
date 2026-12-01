"""Authentification des acteurs et gestion des clés API (§2.8, §5.1, §7.2)."""

import hashlib
import hmac
import secrets

from sqlalchemy import select

from brain.domain.models import Actor
from brain.domain.ontology import ActorKind, OntologyViolationError
from brain.storage.database import ActorRow, DatabaseManager
from brain.storage.event_store import EventStore


class AuthenticationError(PermissionError):
    """Levée lorsqu'une clé API est absente, invalide ou révoquée."""


def hash_api_key(raw_key: str) -> str:
    """Calcule le condensat SHA-256 hexadécimal d'une clé API (jamais stockée en clair)."""
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def issue_client_key(
    store: EventStore,
    *,
    actor_id: str,
    actor_kind: ActorKind,
    by_actor_id: str,
    may_write_user_voice: bool = False,
) -> tuple[Actor, str]:
    """Enregistre un acteur et émet une clé API brute (affichée une seule fois)."""
    if actor_kind != ActorKind.HUMAN_CHANNEL and may_write_user_voice and actor_kind != ActorKind.TRUSTED_HOOK:
        raise OntologyViolationError(
            "Seul un 'human_channel' ou 'trusted_hook' peut avoir may_write_user_voice=True."
        )
    raw_key = f"sb_{secrets.token_urlsafe(32)}"
    actor = Actor(
        actor_id=actor_id,
        actor_kind=actor_kind,
        may_write_user_voice=may_write_user_voice,
        may_resolve=False,
        api_key_hash=hash_api_key(raw_key),
    )
    store.register_actor(actor, by_actor_id=by_actor_id)
    return actor, raw_key


def revoke_client_key(
    store: EventStore, *, target_actor_id: str, by_actor_id: str
) -> None:
    """Révoque la clé API d'un client via `ACTOR_KEY_REVOKED`."""
    store.revoke_actor_key(target_actor_id, actor_id=by_actor_id)


def authenticate_api_key(db: DatabaseManager, raw_key: str) -> ActorRow:
    """Résout une clé API brute vers un `ActorRow` authentifié et non révoqué."""
    if not raw_key or not raw_key.strip():
        raise AuthenticationError("Clé API manquante.")
    candidate_hash = hash_api_key(raw_key.strip())
    with db.session() as session:
        rows = session.execute(
            select(ActorRow).where(ActorRow.api_key_hash.is_not(None))
        ).scalars().all()
        for row in rows:
            if row.api_key_hash and hmac.compare_digest(row.api_key_hash, candidate_hash):
                if row.revoked_at is not None:
                    raise AuthenticationError(f"Clé révoquée pour l'acteur '{row.actor_id}'.")
                return row
    raise AuthenticationError("Clé API invalide.")
