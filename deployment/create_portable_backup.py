# Copyright (c) 2026 Tay Yang Long. All Rights Reserved. Designed & Developed by Tay Yang Long.
"""Create a self-contained, sensitive backup for moving the application."""

from __future__ import annotations

import argparse
import hashlib
from io import StringIO
import json
import os
import socket
import sqlite3
import tempfile
import zipfile
import base64
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from dotenv import dotenv_values
from cryptography.fernet import Fernet, InvalidToken


PROJECT_ROOT = Path(__file__).resolve().parents[1]
def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Create a portable encrypted-data backup")
    parser.add_argument("destination", type=Path, help="Output ZIP path")
    parser.add_argument(
        "--allow-running",
        action="store_true",
        help="Run while 127.0.0.1:8000 is listening (documents may change)",
    )
    parser.add_argument("--port", type=int, default=8000, help="Waitress port to check")
    return parser.parse_args()


def service_is_running(port: int = 8000) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.25):
            return True
    except OSError:
        return False


def resolve_path(value: str | None, default: Path) -> Path:
    if not value:
        return default.resolve()
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = PROJECT_ROOT / candidate
    return candidate.resolve()


def sqlite_path(database_url: str | None) -> Path:
    if not database_url:
        return (PROJECT_ROOT / "instance" / "dorm_staff.db").resolve()
    prefix = "sqlite:///"
    if not database_url.startswith(prefix):
        raise RuntimeError("Portable backup currently supports SQLite DATABASE_URL only.")
    raw = database_url[len(prefix) :]
    if raw == ":memory:":
        raise RuntimeError("An in-memory SQLite database cannot be backed up.")
    # sqlite:////C:/... 或 sqlite:///C:/... 在 Windows 都可能出現。
    raw = raw.lstrip("/") if len(raw) > 2 and raw[1:3] == ":/" else raw
    candidate = Path(raw)
    if not candidate.is_absolute():
        # Flask-SQLAlchemy resolves a relative SQLite path from Flask's
        # instance directory, not from the process working directory.
        candidate = PROJECT_ROOT / "instance" / candidate
    return candidate.resolve()


def portable_env(source: dict[str, str | None]) -> str:
    values = {key: value for key, value in source.items() if value is not None}
    values.update(
        {
            "DATABASE_URL": "sqlite:///dorm_staff.db",
            "DOCUMENT_STORAGE_DIR": "instance/private_documents",
            "DOCUMENT_KEY_DIR": "instance/private_keys",
            "DOCUMENT_KEY_BACKUP_DIR": "instance/private_keys/backup",
        }
    )
    lines = [f"{key}={value}" for key, value in sorted(values.items())]
    return "\n".join(lines) + "\n"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def add_file(
    archive: zipfile.ZipFile,
    source: Path,
    archive_name: str,
    manifest_files: dict[str, dict[str, object]],
) -> None:
    data = source.read_bytes()
    archive.writestr(archive_name, data)
    manifest_files[archive_name] = {"size": len(data), "sha256": sha256_bytes(data)}


def add_tree(
    archive: zipfile.ZipFile,
    source_root: Path,
    archive_root: str,
    manifest_files: dict[str, dict[str, object]],
) -> None:
    if not source_root.exists():
        return
    for path in source_root.rglob("*"):
        if path.is_file():
            relative = path.relative_to(source_root).as_posix()
            add_file(archive, path, f"{archive_root}/{relative}", manifest_files)


def _legacy_keys(env: dict[str, str | None], key_dir: Path) -> list[bytes]:
    secrets = [str(env.get("SECRET_KEY") or "")]
    recovery_env = key_dir / "backup" / "application-env.backup"
    if recovery_env.is_file():
        backup_secret = dotenv_values(recovery_env).get("SECRET_KEY")
        if backup_secret:
            secrets.append(str(backup_secret))
    return [
        base64.urlsafe_b64encode(hashlib.sha256(b"staff-document:" + secret.encode("utf-8")).digest())
        for secret in dict.fromkeys(secrets) if secret
    ]


def _documents_match(keys: list[bytes], db_path: Path, document_dir: Path) -> bool:
    try:
        fernets = []
        for key in keys:
            try:
                fernets.append(Fernet(key))
            except (TypeError, ValueError):
                continue
        if not fernets:
            return False
        with closing(sqlite3.connect(db_path)) as connection:
            table = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='staff_documents'"
            ).fetchone()
            documents = connection.execute(
                "SELECT storage_key, sha256 FROM staff_documents WHERE storage_key IS NOT NULL"
            ).fetchall() if table else []
        for storage_key, expected_sha256 in documents:
            path = (document_dir / str(storage_key).replace(chr(92), "/")).resolve()
            if document_dir != path and document_dir not in path.parents:
                return False
            encrypted = path.read_bytes()
            matched = False
            for fernet in fernets:
                try:
                    plaintext = fernet.decrypt(encrypted)
                except InvalidToken:
                    continue
                if not expected_sha256 or sha256_bytes(plaintext) == expected_sha256:
                    matched = True
                    break
            if not matched:
                return False
        return True
    except (OSError, sqlite3.Error, TypeError, ValueError, InvalidToken):
        return False


def _document_key_candidates(env: dict[str, str | None], key_dir: Path) -> list[bytes]:
    candidates = []
    for path in (key_dir / "document-fernet.key", key_dir / "backup" / "document-fernet.key"):
        if path.is_file():
            try:
                candidates.append(path.read_bytes().strip())
            except OSError:
                pass
    return list(dict.fromkeys(candidates + _legacy_keys(env, key_dir)))


def verify_backup(archive_path: Path) -> dict[str, object]:
    """Verify every manifest checksum and run SQLite integrity_check on the snapshot."""
    with zipfile.ZipFile(archive_path) as archive:
        manifest = json.loads(archive.read("PORTABLE_BACKUP_MANIFEST.json"))
        if manifest.get("format") != "dorm-staff-portable-backup-v1":
            raise RuntimeError("Backup manifest format is not supported.")
        for name, expected in manifest.get("files", {}).items():
            data = archive.read(name)
            if len(data) != expected["size"] or sha256_bytes(data) != expected["sha256"]:
                raise RuntimeError(f"Backup verification failed for {name}.")
        with tempfile.TemporaryDirectory(prefix="dorm-staff-backup-check-") as temp_dir:
            database = Path(temp_dir) / "dorm_staff.db"
            database.write_bytes(archive.read("instance/dorm_staff.db"))
            connection = sqlite3.connect(database)
            try:
                result = connection.execute("PRAGMA integrity_check").fetchone()[0]
                has_documents_table = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='staff_documents'"
                ).fetchone()
                documents = (
                    connection.execute(
                        "SELECT storage_key, sha256 FROM staff_documents WHERE storage_key IS NOT NULL"
                    ).fetchall()
                    if has_documents_table else []
                )
            finally:
                connection.close()
            if result != "ok":
                raise RuntimeError(f"SQLite integrity_check failed: {result}")
            fernets: list[Fernet] = []
            if documents:
                for key_name in (
                    "instance/private_keys/document-fernet.key",
                    "instance/private_keys/backup/document-fernet.key",
                ):
                    if key_name in archive.namelist():
                        try:
                            fernets.append(Fernet(archive.read(key_name).strip()))
                        except (TypeError, ValueError):
                            pass
                for env_name in (".env", "instance/private_keys/backup/application-env.backup"):
                    try:
                        backup_env = dotenv_values(stream=StringIO(archive.read(env_name).decode("utf-8")))
                        secret = backup_env.get("SECRET_KEY")
                        if secret:
                            fernets.append(Fernet(base64.urlsafe_b64encode(
                                hashlib.sha256(b"staff-document:" + str(secret).encode("utf-8")).digest()
                            )))
                    except (KeyError, TypeError, ValueError, UnicodeDecodeError):
                        continue
                if not fernets:
                    raise RuntimeError("Backup document encryption key is missing or invalid.")
            for storage_key, expected_sha256 in documents:
                archive_name = f"instance/private_documents/{str(storage_key).replace(chr(92), '/')}"
                try:
                    encrypted = archive.read(archive_name)
                    plaintext = None
                    for fernet in fernets:
                        try:
                            candidate = fernet.decrypt(encrypted)
                        except InvalidToken:
                            continue
                        if expected_sha256 and sha256_bytes(candidate) != expected_sha256:
                            continue
                        plaintext = candidate
                        break
                    if plaintext is None:
                        raise InvalidToken
                except (KeyError, InvalidToken) as exc:
                    raise RuntimeError(f"Backup document is missing or cannot be decrypted: {storage_key}") from exc
            manifest["verified_document_count"] = len(documents)
    return manifest


def create_backup(
    destination: Path, *, allow_running: bool = False, port: int = 8000
) -> dict[str, object]:
    destination = destination.expanduser().resolve()
    if not 1 <= port <= 65535:
        raise RuntimeError("Port must be between 1 and 65535.")
    if service_is_running(port) and not allow_running:
        raise RuntimeError(
            f"A service is running on 127.0.0.1:{port}. Stop the scheduled service, "
            "or use --allow-running only when no document upload is in progress."
        )

    env_path = PROJECT_ROOT / ".env"
    if not env_path.exists():
        raise RuntimeError(".env not found; data and key locations cannot be resolved.")
    env = dotenv_values(env_path)
    db_path = sqlite_path(env.get("DATABASE_URL"))
    document_dir = resolve_path(
        env.get("DOCUMENT_STORAGE_DIR"), PROJECT_ROOT / "instance" / "private_documents"
    )
    key_dir = resolve_path(
        env.get("DOCUMENT_KEY_DIR"), PROJECT_ROOT / "instance" / "private_keys"
    )
    if not db_path.is_file():
        raise RuntimeError(f"SQLite database not found: {db_path}")
    if not key_dir.is_dir():
        raise RuntimeError(f"Document key directory not found: {key_dir}")
    key_candidates = _document_key_candidates(env, key_dir)
    if not _documents_match(key_candidates, db_path, document_dir):
        raise RuntimeError("文件金鑰無法解密既有文件；請從可用備份還原原金鑰後再備份。")

    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary_destination = destination.with_name(f".{destination.name}.tmp")
    temporary_destination.unlink(missing_ok=True)
    manifest_files: dict[str, dict[str, object]] = {}
    created_at = datetime.now(timezone.utc).isoformat()

    try:
        with tempfile.TemporaryDirectory(prefix="dorm-staff-backup-") as temp_dir:
            db_snapshot = Path(temp_dir) / "dorm_staff.db"
            source_db = sqlite3.connect(db_path)
            target_db = sqlite3.connect(db_snapshot)
            try:
                source_db.backup(target_db)
            finally:
                target_db.close()
                source_db.close()

            with zipfile.ZipFile(temporary_destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                add_file(archive, db_snapshot, "instance/dorm_staff.db", manifest_files)
                add_tree(archive, document_dir, "instance/private_documents", manifest_files)
                add_tree(archive, key_dir, "instance/private_keys", manifest_files)

                env_data = portable_env(env).encode("utf-8")
                archive.writestr(".env", env_data)
                manifest_files[".env"] = {"size": len(env_data), "sha256": sha256_bytes(env_data)}
                manifest = {
                    "format": "dorm-staff-portable-backup-v1",
                    "created_at_utc": created_at,
                    "file_count": len(manifest_files),
                    "files": manifest_files,
                }
                archive.writestr(
                    "PORTABLE_BACKUP_MANIFEST.json",
                    json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
                )
        verified = verify_backup(temporary_destination)
        os.replace(temporary_destination, destination)
        return verified
    finally:
        temporary_destination.unlink(missing_ok=True)


def main() -> int:
    args = parse_args()
    create_backup(args.destination, allow_running=args.allow_running, port=args.port)

    print("Backup created successfully.")
    print(
        "WARNING: this ZIP contains the database, personal data, document keys, "
        "and SECRET_KEY. Store it on encrypted media with restricted access."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
