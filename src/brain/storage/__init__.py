"""Couche de persistance : SQLite WAL, Event Store et Vault Obsidian L0."""

from brain.storage.database import Base, DatabaseManager, create_db_engine
from brain.storage.event_store import EventStore, EventStoreError
from brain.storage.vault_fs import (
    CapturedNote,
    FrozenSource,
    VaultError,
    VaultImmutabilityError,
    VaultIntegrityError,
    VaultManager,
    sha256_bytes,
    sha256_file,
)

__all__ = [
    "Base",
    "CapturedNote",
    "DatabaseManager",
    "EventStore",
    "EventStoreError",
    "FrozenSource",
    "VaultError",
    "VaultImmutabilityError",
    "VaultIntegrityError",
    "VaultManager",
    "create_db_engine",
    "sha256_bytes",
    "sha256_file",
]
