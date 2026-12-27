"""Core logic for structured .sgbackup archives, diagnostics, integrity verification, restore, and migration."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from desktop.instance_manager import SingleInstanceGuard
from desktop.paths import ensure_data_layout
from version import APP_NAME, APP_VERSION, SCHEMA_VERSION

REQUIRED_TABLES = {
    "settings", "parts", "customers", "purchases", "purchase_items",
    "sales", "sale_items", "services", "service_items", "stock_movements",
}
TRACKED_COUNT_TABLES = (
    "customers", "parts", "purchases", "sales", "services",
    "stock_movements", "invoice_revisions", "whatsapp_deliveries", "upi_qr_profiles",
    "vehicles", "job_cards", "job_card_activity_history", "job_card_delivery", "job_card_document_sharing",
    "service_charges_master", "tyre_profiles", "tyre_fitments",
)
SENSITIVE_SETTING_KEYS = ("owner_pin_hash", "owner_recovery_hash", "whatsapp_webhook_sync_token")


def _ro_uri(path: Path) -> str:
    return f"{path.resolve().as_uri()}?mode=ro"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _db_record_counts(db_path: Path) -> dict[str, int]:
    conn = sqlite3.connect(_ro_uri(db_path), uri=True)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        counts: dict[str, int] = {}
        for t in TRACKED_COUNT_TABLES:
            counts[t] = int(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]) if t in tables else 0
        return counts
    finally:
        conn.close()


def _db_integrity_and_version(db_path: Path) -> tuple[str, int, set[str]]:
    conn = sqlite3.connect(_ro_uri(db_path), uri=True)
    try:
        integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
        user_ver = int(conn.execute("PRAGMA user_version").fetchone()[0])
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        return integrity, user_ver, tables
    finally:
        conn.close()


def default_backup_path(data_layout: dict[str, Path]) -> Path:
    backups_root = data_layout.get("backups_root") or data_layout["backups_dir"]
    backups_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    return backups_root / f"SwarnaGowri_Backup_{stamp}.sgbackup"


def get_database_diagnostics(data_layout: dict[str, Path] | None = None) -> dict[str, Any]:
    """Inspect the expected database path without ever creating an empty database."""
    layout = data_layout or ensure_data_layout(create_dirs=False)
    db_path = layout["db_path"]
    info: dict[str, Any] = {
        "data_root": str(layout["data_root"]),
        "db_path": str(db_path),
        "backups_root": str(layout.get("backups_root") or layout["backups_dir"]),
        "exists": False,
        "size_bytes": 0,
        "last_modified": "—",
        "integrity": "Not checked",
        "status": "Not initialized",
        "record_counts": {},
    }
    if not db_path.exists():
        return info
    if not db_path.is_file():
        info["status"] = "Database unavailable"
        return info

    stat = db_path.stat()
    info["exists"] = True
    info["size_bytes"] = int(stat.st_size)
    info["last_modified"] = datetime.fromtimestamp(stat.st_mtime).strftime("%d %b %Y, %I:%M %p")

    if stat.st_size < 100:
        info["status"] = "Database integrity error"
        info["integrity"] = "File is empty or incomplete"
        return info

    with db_path.open("rb") as fh:
        if fh.read(16) != b"SQLite format 3\x00":
            info["status"] = "Database integrity error"
            info["integrity"] = "File is not a valid SQLite database"
            return info

    try:
        integrity, _, tables = _db_integrity_and_version(db_path)
        info["integrity"] = integrity
        if integrity != "ok":
            info["status"] = "Database integrity error"
            return info
        if not REQUIRED_TABLES.issubset(tables):
            info["status"] = "Database integrity error"
            info["integrity"] = "Missing required tables"
            return info
        info["record_counts"] = _db_record_counts(db_path)
        info["status"] = "Initialized"
    except sqlite3.DatabaseError:
        info["status"] = "Database integrity error"
        info["integrity"] = "Database file is corrupted"
    except sqlite3.Error:
        info["status"] = "Database unavailable"
        info["integrity"] = "Unable to read database"
    return info


def is_main_app_running(data_layout: dict[str, Path] | None = None) -> bool:
    layout = data_layout or ensure_data_layout()
    guard = SingleInstanceGuard(lock_dir=layout["logs_dir"])
    acquired = guard.acquire()
    if acquired:
        guard.release()
        return False
    return True


def _open_zip_write(path: Path, password: str | None = None):
    if password:
        try:
            import pyzipper
            zf = pyzipper.AESZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, encryption=pyzipper.WZ_AES)
            zf.setpassword(password.encode("utf-8"))
            return zf
        except ImportError as exc:
            raise RuntimeError("Password-protected archives require pyzipper.") from exc
    return zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED)


def _open_zip_read(path: Path, password: str | None = None):
    if password:
        try:
            import pyzipper
            zf = pyzipper.AESZipFile(path, "r")
            zf.setpassword(password.encode("utf-8"))
            return zf
        except ImportError:
            pass
    zf = zipfile.ZipFile(path, "r")
    if password:
        zf.setpassword(password.encode("utf-8"))
    return zf


def create_structured_backup(
    data_layout: dict[str, Path],
    output_path: Path | None = None,
    password: str | None = None,
) -> dict[str, Any]:
    """Create a structured .sgbackup archive without PINs or WhatsApp tokens."""
    db_path = data_layout["db_path"]
    if not db_path.is_file():
        raise FileNotFoundError(
            "No garage database has been initialized yet. Please open SWARNA GOWRI AUTO WORLD first."
        )

    dest = output_path or default_backup_path(data_layout)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp_s:
        tmp = Path(tmp_s)
        staged_db_dir = tmp / "database"
        staged_db_dir.mkdir(parents=True)
        staged_db = staged_db_dir / "garage.db"

        src = sqlite3.connect(db_path, timeout=15)
        dst = sqlite3.connect(staged_db)
        try:
            src.backup(dst)
            dst.commit()
        finally:
            dst.close()
            src.close()

        clean_conn = sqlite3.connect(staged_db)
        try:
            placeholders = ",".join("?" for _ in SENSITIVE_SETTING_KEYS)
            clean_conn.execute(f"DELETE FROM settings WHERE key IN ({placeholders})", SENSITIVE_SETTING_KEYS)
            clean_conn.commit()
        finally:
            clean_conn.close()

        integrity, schema_ver, tables = _db_integrity_and_version(staged_db)
        if integrity != "ok":
            raise RuntimeError(f"Database failed integrity check: {integrity}")
        counts = _db_record_counts(staged_db)

        staged_meta_dir = tmp / "metadata"
        staged_meta_dir.mkdir(parents=True)
        meta_file = staged_meta_dir / "export_info.json"
        meta_file.write_text(
            json.dumps({
                "exported_at": datetime.now().isoformat(timespec="seconds"),
                "secrets_excluded": True,
                "tables": sorted(tables),
            }, indent=2),
            encoding="utf-8",
        )

        checksums: dict[str, str] = {
            "database/garage.db": _sha256_file(staged_db),
            "metadata/export_info.json": _sha256_file(meta_file),
        }

        staged_inv_dir = tmp / "invoices"
        staged_inv_dir.mkdir(parents=True)
        inv_root = data_layout["invoices_dir"]
        if inv_root.is_dir():
            for pdf in sorted(inv_root.rglob("*.pdf")):
                rel = pdf.relative_to(inv_root)
                dest_pdf = staged_inv_dir / rel
                dest_pdf.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(pdf, dest_pdf)
                arc_name = f"invoices/{rel.as_posix()}"
                checksums[arc_name] = _sha256_file(dest_pdf)

        qr_root = data_layout.get("upi_qr_dir")
        if qr_root and Path(qr_root).is_dir():
            staged_qr_dir = tmp / "upi_qr_images"
            staged_qr_dir.mkdir(parents=True, exist_ok=True)
            for qr_file in sorted(Path(qr_root).iterdir()):
                if qr_file.is_file():
                    dest_qr = staged_qr_dir / qr_file.name
                    shutil.copy2(qr_file, dest_qr)
                    checksums[f"upi_qr_images/{qr_file.name}"] = _sha256_file(dest_qr)

        jc_root = data_layout.get("job_cards_dir")
        if jc_root and Path(jc_root).is_dir():
            staged_jc_dir = tmp / "job_cards"
            staged_jc_dir.mkdir(parents=True, exist_ok=True)
            for jc_pdf in sorted(Path(jc_root).rglob("*.pdf")):
                rel = jc_pdf.relative_to(Path(jc_root))
                dest_jc = staged_jc_dir / rel
                dest_jc.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(jc_pdf, dest_jc)
                checksums[f"job_cards/{rel.as_posix()}"] = _sha256_file(dest_jc)

        tyre_img_root = data_layout.get("tyre_images_dir")
        if tyre_img_root and Path(tyre_img_root).is_dir():
            staged_tyre_dir = tmp / "tyre_images"
            staged_tyre_dir.mkdir(parents=True, exist_ok=True)
            for t_file in sorted(Path(tyre_img_root).iterdir()):
                if t_file.is_file():
                    dest_t = staged_tyre_dir / t_file.name
                    shutil.copy2(t_file, dest_t)
                    checksums[f"tyre_images/{t_file.name}"] = _sha256_file(dest_t)

        manifest = {
            "app_name": APP_NAME,
            "app_version": APP_VERSION,
            "schema_version": schema_ver or SCHEMA_VERSION,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "integrity_result": integrity,
            "record_counts": counts,
            "total_records": sum(counts.values()),
            "checksums": checksums,
            "password_protected": bool(password),
            "archive_path": str(dest),
            "archive_filename": dest.name,
        }
        manifest_path = tmp / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        with _open_zip_write(dest, password=password) as zf:
            zf.write(manifest_path, "manifest.json")
            for arc_name in sorted(checksums):
                zf.write(tmp / arc_name, arc_name)

        manifest["archive_size_bytes"] = dest.stat().st_size
        return manifest


def inspect_and_verify_backup(archive_path: Path, password: str | None = None) -> dict[str, Any]:
    """Extract into temp directory, validate manifest, checksums, integrity, and schema."""
    if not archive_path.is_file():
        raise FileNotFoundError("Backup archive does not exist.")
    with tempfile.TemporaryDirectory() as tmp_s:
        tmp = Path(tmp_s)
        with _open_zip_read(archive_path, password=password) as zf:
            zf.extractall(tmp)

        manifest_path = tmp / "manifest.json"
        if not manifest_path.is_file():
            raise ValueError("Invalid backup archive: manifest.json is missing.")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        checksums = manifest.get("checksums") or {}
        if "database/garage.db" not in checksums:
            raise ValueError("Invalid backup archive: database/garage.db missing from manifest.")
        for arc_name, expected_sha in checksums.items():
            target = (tmp / arc_name).resolve()
            if not str(target).startswith(str(tmp.resolve())) or not target.is_file():
                raise ValueError(f"Backup archive is missing file: {arc_name}")
            actual_sha = _sha256_file(target)
            if actual_sha != expected_sha:
                raise ValueError(f"Checksum mismatch for {arc_name}.")

        db_file = tmp / "database" / "garage.db"
        integrity, schema_ver, tables = _db_integrity_and_version(db_file)
        if integrity != "ok":
            raise ValueError(f"SQLite integrity check failed: {integrity}")
        missing = REQUIRED_TABLES - tables
        if missing:
            raise ValueError(f"Backup database missing required tables: {', '.join(sorted(missing))}")
        if schema_ver > SCHEMA_VERSION:
            raise ValueError(f"Backup schema version ({schema_ver}) is newer than this app ({SCHEMA_VERSION}).")

        live_counts = _db_record_counts(db_file)
        return {
            "valid": True,
            "manifest": manifest,
            "integrity": integrity,
            "schema_version": schema_ver,
            "record_counts": live_counts,
            "invoice_files": [k for k in checksums if k.startswith("invoices/")],
        }


def restore_structured_backup(
    archive_path: Path,
    data_layout: dict[str, Path],
    password: str | None = None,
    confirm: bool = False,
) -> dict[str, Any]:
    """Safely restore a verified .sgbackup archive after creating a pre-restore safety backup."""
    if not confirm:
        raise ValueError("Explicit confirmation is required before overwriting an existing database.")
    if is_main_app_running(data_layout):
        raise RuntimeError(f"{APP_NAME} appears to be running. Please close it before restoring a backup.")

    verification = inspect_and_verify_backup(archive_path, password=password)
    db_path = data_layout["db_path"]

    safety_path: Path | None = None
    if db_path.is_file():
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        backups_root = data_layout.get("backups_root") or data_layout["backups_dir"]
        safety_path = backups_root / f"PreRestore_Safety_{stamp}.sgbackup"
        create_structured_backup(data_layout, safety_path)

    with tempfile.TemporaryDirectory() as tmp_s:
        tmp = Path(tmp_s)
        with _open_zip_read(archive_path, password=password) as zf:
            zf.extractall(tmp)
        extracted_db = tmp / "database" / "garage.db"

        db_path.parent.mkdir(parents=True, exist_ok=True)
        src = sqlite3.connect(extracted_db)
        dst = sqlite3.connect(db_path)
        try:
            src.backup(dst)
            dst.commit()
        finally:
            dst.close()
            src.close()

        extracted_inv = tmp / "invoices"
        if extracted_inv.is_dir():
            inv_dest = data_layout["invoices_dir"]
            inv_dest.mkdir(parents=True, exist_ok=True)
            for pdf in extracted_inv.rglob("*.pdf"):
                rel = pdf.relative_to(extracted_inv)
                out_pdf = inv_dest / rel
                out_pdf.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(pdf, out_pdf)

        extracted_qr = tmp / "upi_qr_images"
        if extracted_qr.is_dir() and data_layout.get("upi_qr_dir"):
            qr_dest = Path(data_layout["upi_qr_dir"])
            qr_dest.mkdir(parents=True, exist_ok=True)
            for qr_file in extracted_qr.iterdir():
                if qr_file.is_file():
                    shutil.copy2(qr_file, qr_dest / qr_file.name)

        extracted_jc = tmp / "job_cards"
        if extracted_jc.is_dir() and data_layout.get("job_cards_dir"):
            jc_dest = Path(data_layout["job_cards_dir"])
            jc_dest.mkdir(parents=True, exist_ok=True)
            for jc_pdf in extracted_jc.rglob("*.pdf"):
                rel = jc_pdf.relative_to(extracted_jc)
                out_jc = jc_dest / rel
                out_jc.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(jc_pdf, out_jc)

        extracted_tyre_img = tmp / "tyre_images"
        if extracted_tyre_img.is_dir() and data_layout.get("tyre_images_dir"):
            tyre_dest = Path(data_layout["tyre_images_dir"])
            tyre_dest.mkdir(parents=True, exist_ok=True)
            for t_file in extracted_tyre_img.iterdir():
                if t_file.is_file():
                    shutil.copy2(t_file, tyre_dest / t_file.name)

    restored_counts = _db_record_counts(db_path)
    if restored_counts != verification["record_counts"]:
        raise RuntimeError("Post-restore record count verification failed.")
    mismatches = reconcile_stock_against_movements(db_path)

    return {
        "restored": True,
        "safety_backup": str(safety_path) if safety_path else "",
        "record_counts": restored_counts,
        "stock_mismatches": mismatches,
    }


def preview_legacy_migration(source_db_path: Path) -> dict[str, Any]:
    """Read-only inspection of an existing garage.db before migration."""
    if not source_db_path.is_file():
        raise FileNotFoundError(f"Source database not found: {source_db_path}")
    integrity, schema_ver, tables = _db_integrity_and_version(source_db_path)
    if integrity != "ok":
        raise ValueError(f"Source database failed integrity check: {integrity}")
    missing = REQUIRED_TABLES - tables
    if missing:
        raise ValueError(f"Source database is missing required tables: {', '.join(sorted(missing))}")
    counts = _db_record_counts(source_db_path)
    return {
        "source_path": str(source_db_path),
        "integrity": integrity,
        "schema_version": schema_ver,
        "record_counts": counts,
    }


def reconcile_stock_against_movements(db_path: Path) -> list[dict[str, Any]]:
    """Return any parts whose qty differs from sum(stock_movements.qty_change)."""
    conn = sqlite3.connect(_ro_uri(db_path), uri=True)
    conn.row_factory = sqlite3.Row
    try:
        mismatches = []
        for p in conn.execute("SELECT id, part_no, name, qty FROM parts ORDER BY id").fetchall():
            mov_sum = conn.execute(
                "SELECT COALESCE(SUM(qty_change), 0) FROM stock_movements WHERE part_id=?", (p["id"],)
            ).fetchone()[0]
            if round(float(p["qty"]) - float(mov_sum), 3) != 0:
                mismatches.append({
                    "part_no": p["part_no"],
                    "name": p["name"],
                    "qty": float(p["qty"]),
                    "movements_sum": float(mov_sum),
                })
        return mismatches
    finally:
        conn.close()


def migrate_existing_database(
    source_db_path: Path,
    data_layout: dict[str, Path],
    source_invoices_dir: Path | None = None,
    confirm: bool = False,
) -> dict[str, Any]:
    """Migrate an existing Flask/SQLite garage.db into the desktop data layout without importing secrets."""
    if not confirm:
        raise ValueError("Explicit confirmation is required before migrating into the desktop database.")
    if is_main_app_running(data_layout):
        raise RuntimeError(f"{APP_NAME} appears to be running. Please close it first.")

    preview = preview_legacy_migration(source_db_path)
    target_db = data_layout["db_path"]

    safety_path: Path | None = None
    if target_db.is_file():
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        backups_root = data_layout.get("backups_root") or data_layout["backups_dir"]
        safety_path = backups_root / f"PreMigration_Safety_{stamp}.sgbackup"
        create_structured_backup(data_layout, safety_path)

    target_db.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(source_db_path)
    dst = sqlite3.connect(target_db)
    try:
        src.backup(dst)
        dst.commit()
    finally:
        dst.close()
        src.close()

    conn = sqlite3.connect(target_db)
    try:
        placeholders = ",".join("?" for _ in SENSITIVE_SETTING_KEYS)
        conn.execute(f"DELETE FROM settings WHERE key IN ({placeholders})", SENSITIVE_SETTING_KEYS)
        conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('setup_completed','1')")
        conn.commit()
    finally:
        conn.close()

    if source_invoices_dir and source_invoices_dir.is_dir():
        dest_inv = data_layout["invoices_dir"]
        dest_inv.mkdir(parents=True, exist_ok=True)
        for pdf in source_invoices_dir.rglob("*.pdf"):
            rel = pdf.relative_to(source_invoices_dir)
            out_pdf = dest_inv / rel
            out_pdf.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(pdf, out_pdf)

    post_counts = _db_record_counts(target_db)
    mismatches = reconcile_stock_against_movements(target_db)
    return {
        "migrated": True,
        "safety_backup": str(safety_path) if safety_path else "",
        "source_counts": preview["record_counts"],
        "migrated_counts": post_counts,
        "stock_mismatches": mismatches,
    }
