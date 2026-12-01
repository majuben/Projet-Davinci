"""Sauvegarde atomique et restauration complète (`brain backup`, §8 & §10.3 & Éval 17)."""

import hashlib
import json
import shutil
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from brain.config import BrainSettings
from brain.domain.ontology import ClockFn, format_utc_iso, utc_now


class BackupError(RuntimeError):
    """Erreur levée lors de la création ou restauration d'une sauvegarde."""


@dataclass(frozen=True)
class BackupManifest:
    """Manifeste vérifiable d'une sauvegarde complète (`brain.db` + silos + Vault)."""

    backup_dir: Path
    created_at: str
    method: str
    main_db_sha256: str
    sensitive_silos: dict[str, str]
    vault_file_count: int
    vault_sensitive_file_count: int


@dataclass(frozen=True)
class RestoreReport:
    """Bilan de restauration et contrôle d'intégrité (`PRAGMA integrity_check`)."""

    restored_db_path: Path
    restored_silos: tuple[str, ...]
    vault_file_count: int
    vault_sensitive_file_count: int
    integrity_ok: bool


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def sqlite_backup_file(src_path: Path, dest_path: Path, *, use_vacuum: bool = False) -> None:
    """Copie cohérente d'une base SQLite WAL via `.backup()` ou `VACUUM INTO`."""
    if not src_path.is_file():
        raise BackupError(f"Base SQLite source introuvable : {src_path}")

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        remnant = Path(f"{dest_path}{suffix}")
        if remnant.exists():
            remnant.unlink()

    src_conn = sqlite3.connect(str(src_path), timeout=10.0)
    try:
        if use_vacuum:
            escaped = str(dest_path.resolve()).replace("'", "''")
            src_conn.execute(f"VACUUM INTO '{escaped}'")
        else:
            dest_conn = sqlite3.connect(str(dest_path))
            try:
                src_conn.backup(dest_conn)
            finally:
                dest_conn.close()
    finally:
        src_conn.close()


def _copy_tree_clean(src: Path, dst: Path) -> int:
    if dst.exists():
        shutil.rmtree(dst)
    if not src.exists():
        return 0
    shutil.copytree(src, dst)
    return sum(1 for p in dst.rglob("*") if p.is_file())


def _check_sqlite_integrity(db_path: Path) -> bool:
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute("PRAGMA integrity_check;").fetchone()
        return row is not None and row[0] == "ok"
    finally:
        conn.close()


def create_backup(
    settings: BrainSettings,
    destination: Path,
    *,
    use_vacuum: bool = False,
    include_vault: bool = True,
    clock: ClockFn = utc_now,
) -> BackupManifest:
    """Crée une sauvegarde complète cohérente (`brain.db`, silos sensibles `box_*.sqlite` & Vault)."""
    dest_dir = destination.resolve()
    if str(settings.db_path) == ":memory:" or not settings.db_path.is_file():
        raise BackupError(f"Base principale introuvable ou en mémoire : {settings.db_path}")

    dest_dir.mkdir(parents=True, exist_ok=True)
    main_dest = dest_dir / "brain.sqlite"
    sqlite_backup_file(settings.db_path, main_dest, use_vacuum=use_vacuum)
    main_sha = _sha256_file(main_dest)

    silo_hashes: dict[str, str] = {}
    if settings.sensitive_db_dir.is_dir():
        silo_dest_dir = dest_dir / "sensitive_boxes"
        for silo_file in sorted(settings.sensitive_db_dir.glob("box_*.sqlite")):
            silo_out = silo_dest_dir / silo_file.name
            sqlite_backup_file(silo_file, silo_out, use_vacuum=use_vacuum)
            silo_hashes[silo_file.name] = _sha256_file(silo_out)

    vault_count = 0
    sens_vault_count = 0
    if include_vault:
        vault_count = _copy_tree_clean(settings.vault_dir, dest_dir / "vault")
        sens_vault_count = _copy_tree_clean(
            settings.vault_sensitive_dir, dest_dir / "vault-sensitive"
        )

    created_iso = format_utc_iso(clock())
    method = "vacuum_into" if use_vacuum else "sqlite_backup"
    manifest_payload = {
        "schema_version": 1,
        "created_at": created_iso,
        "method": method,
        "main_db_sha256": main_sha,
        "sensitive_silos": silo_hashes,
        "vault_file_count": vault_count,
        "vault_sensitive_file_count": sens_vault_count,
    }
    (dest_dir / "manifest.json").write_text(
        json.dumps(manifest_payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    return BackupManifest(
        backup_dir=dest_dir,
        created_at=created_iso,
        method=method,
        main_db_sha256=main_sha,
        sensitive_silos=silo_hashes,
        vault_file_count=vault_count,
        vault_sensitive_file_count=sens_vault_count,
    )


def restore_backup(
    backup_dir: Path,
    target_settings: BrainSettings,
    *,
    verify_integrity: bool = True,
) -> RestoreReport:
    """Restaure une sauvegarde vérifiée (`manifest.json` + SHA-256 + `PRAGMA integrity_check`)."""
    src_dir = backup_dir.resolve()
    manifest_path = src_dir / "manifest.json"
    main_src = src_dir / "brain.sqlite"
    if not manifest_path.is_file() or not main_src.is_file():
        raise BackupError(f"Sauvegarde invalide ou incomplète dans {src_dir}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if _sha256_file(main_src) != manifest.get("main_db_sha256"):
        raise BackupError("Somme SHA-256 invalide pour brain.sqlite.")

    silos_expected: dict[str, str] = dict(manifest.get("sensitive_silos", {}))
    for silo_name, expected_sha in silos_expected.items():
        silo_src = src_dir / "sensitive_boxes" / silo_name
        if not silo_src.is_file() or _sha256_file(silo_src) != expected_sha:
            raise BackupError(f"Somme SHA-256 invalide ou fichier manquant pour '{silo_name}'.")

    sqlite_backup_file(main_src, target_settings.db_path)

    restored_silos: list[str] = []
    if target_settings.sensitive_db_dir.exists():
        for existing in target_settings.sensitive_db_dir.glob("box_*.sqlite*"):
            existing.unlink()
    for silo_name in sorted(silos_expected):
        silo_src = src_dir / "sensitive_boxes" / silo_name
        silo_dst = target_settings.sensitive_db_dir / silo_name
        sqlite_backup_file(silo_src, silo_dst)
        restored_silos.append(silo_name)

    vault_count = _copy_tree_clean(src_dir / "vault", target_settings.vault_dir)
    sens_vault_count = _copy_tree_clean(
        src_dir / "vault-sensitive", target_settings.vault_sensitive_dir
    )

    integrity_ok = True
    if verify_integrity:
        if not _check_sqlite_integrity(target_settings.db_path):
            integrity_ok = False
        for silo_name in restored_silos:
            if not _check_sqlite_integrity(target_settings.sensitive_db_dir / silo_name):
                integrity_ok = False
        if not integrity_ok:
            raise BackupError("Échec de `PRAGMA integrity_check` après restauration.")

    return RestoreReport(
        restored_db_path=target_settings.db_path,
        restored_silos=tuple(restored_silos),
        vault_file_count=vault_count,
        vault_sensitive_file_count=sens_vault_count,
        integrity_ok=integrity_ok,
    )
