"""Path resolution separating read-only bundled assets from writable owner data."""
from __future__ import annotations

import os
import sys
from pathlib import Path

from version import APP_SHORT_NAME


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"))


def get_resource_root() -> Path:
    """Return directory containing bundled templates, static assets, and code."""
    if is_frozen():
        return Path(sys._MEIPASS)  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent.parent


def get_data_root() -> Path:
    """
    Return the writable per-user business data directory.
    - Respects SWARNA_GOWRI_DATA_DIR when explicitly set (used in tests/CI).
    - On Windows: %LOCALAPPDATA%\\SwarnaGowriAutoWorld
    - On macOS/Linux dev mode: <repo>/instance (preserves existing dev DB unless overridden)
    """
    override = os.environ.get("SWARNA_GOWRI_DATA_DIR", "").strip()
    if override:
        root = Path(override).expanduser().resolve()
    elif os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app_data:
            root = Path(local_app_data) / APP_SHORT_NAME
        else:
            root = Path.home() / "AppData" / "Local" / APP_SHORT_NAME
    elif is_frozen():
        root = Path.home() / f".{APP_SHORT_NAME}"
    else:
        root = Path(__file__).resolve().parent.parent / "instance"
    root.mkdir(parents=True, exist_ok=True)
    return root


def ensure_data_layout(data_root: Path | None = None) -> dict[str, Path]:
    """Ensure the writable business data directory structure exists."""
    root = data_root or get_data_root()
    if os.name == "nt" or os.environ.get("SWARNA_GOWRI_DATA_DIR", "").strip() or is_frozen():
        db_dir = root / "database"
        backups_dir = root / "backups" / "daily"
        invoices_dir = root / "invoices"
        sales_invoices_dir = invoices_dir / "sales"
        service_invoices_dir = invoices_dir / "services"
        exports_dir = root / "exports"
        logs_dir = root / "logs"
    else:
        # Local non-Windows development layout stays compatible with existing repo folders
        repo_root = Path(__file__).resolve().parent.parent
        db_dir = root
        backups_dir = repo_root / "backups"
        invoices_dir = root / "invoices"
        sales_invoices_dir = invoices_dir / "sales"
        service_invoices_dir = invoices_dir / "services"
        exports_dir = root / "exports"
        logs_dir = root / "logs"

    for d in (db_dir, backups_dir, invoices_dir, sales_invoices_dir, service_invoices_dir, exports_dir, logs_dir):
        d.mkdir(parents=True, exist_ok=True)

    return {
        "data_root": root,
        "db_dir": db_dir,
        "db_path": db_dir / "garage.db",
        "backups_dir": backups_dir,
        "invoices_dir": invoices_dir,
        "sales_invoices_dir": sales_invoices_dir,
        "service_invoices_dir": service_invoices_dir,
        "exports_dir": exports_dir,
        "logs_dir": logs_dir,
    }
