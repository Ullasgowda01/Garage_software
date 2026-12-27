"""Native Windows desktop launcher using PyWebView (Edge WebView2), Waitress, and Save As bridge."""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any

from desktop.instance_manager import SingleInstanceGuard
from desktop.paths import ensure_data_layout, get_downloads_dir
from desktop.server import LocalWaitressServer
from version import APP_NAME, APP_VERSION


def _setup_logging(logs_dir: Path) -> logging.Logger:
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = logs_dir / "desktop_app.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[logging.FileHandler(log_file, encoding="utf-8")],
    )
    return logging.getLogger("desktop.launcher")


def _show_error_dialog(title: str, message: str) -> None:
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, message, title, 0x10)
            return
        except Exception:
            pass
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(title, message)
        root.destroy()
    except Exception:
        print(f"{title}: {message}", file=sys.stderr)


def _open_in_os(target: Path, select_folder: bool = False) -> None:
    if os.name == "nt":
        if select_folder and target.is_file():
            subprocess.Popen(["explorer", "/select,", str(target)])
        else:
            folder = target.parent if (select_folder and target.is_file()) else target
            os.startfile(str(folder))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        if select_folder and target.is_file():
            subprocess.Popen(["open", "-R", str(target)])
        else:
            subprocess.Popen(["open", str(target.parent if select_folder and target.is_file() else target)])


class DesktopBridge:
    """Secure Python-JS bridge for native Windows Save As dialogs, manual WhatsApp sharing, and opening exported files."""

    def __init__(self, base_url: str, exports_dir: Path, logger: logging.Logger) -> None:
        self.base_url = base_url.rstrip("/")
        self.exports_dir = exports_dir.resolve()
        self.exports_dir.mkdir(parents=True, exist_ok=True)
        self.logger = logger
        self.window: Any = None
        self._approved_saved_files: set[Path] = set()

    def attach_window(self, window: Any) -> None:
        self.window = window

    def _copy_to_clipboard(self, text: str) -> bool:
        try:
            import tkinter as tk
            root = tk.Tk()
            root.withdraw()
            root.clipboard_clear()
            root.clipboard_append(text)
            root.update()
            root.destroy()
            return True
        except Exception:
            return False

    def copy_text(self, text: str) -> dict[str, Any]:
        ok = self._copy_to_clipboard(str(text or ""))
        return {"ok": ok}

    def prepare_manual_whatsapp(
        self,
        kind: str,
        bill_id: int,
        message_text: str = "",
        include_balance_due: bool = False,
    ) -> dict[str, Any]:
        """Prepare latest PDF (+ UPI QR if applicable) in exports/, copy message, open WhatsApp & Explorer."""
        try:
            import json as _json
            if kind == "service":
                endpoint = f"/services/{int(bill_id)}/whatsapp/prepare-manual"
            elif kind == "job_card":
                endpoint = f"/job-cards/{int(bill_id)}/whatsapp/prepare-manual"
            else:
                endpoint = f"/sales/{int(bill_id)}/whatsapp/prepare-manual"
            payload = _json.dumps({
                "message_text": message_text,
                "include_balance_due": bool(include_balance_due),
            }).encode("utf-8")
            req = urllib.request.Request(
                f"{self.base_url}{endpoint}",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = _json.loads(resp.read().decode("utf-8"))
            if not data.get("ok"):
                return {"ok": False, "error": data.get("error") or "Could not prepare WhatsApp files."}

            pdf_path = Path(data["pdf_path"]).resolve()
            if not pdf_path.is_relative_to(self.exports_dir.resolve()) or not pdf_path.is_file():
                return {"ok": False, "error": "Generated invoice PDF could not be verified."}
            self._approved_saved_files.add(pdf_path)

            qr_path_str = data.get("qr_path") or ""
            if qr_path_str:
                qr_path = Path(qr_path_str).resolve()
                if qr_path.is_relative_to(self.exports_dir.resolve()) and qr_path.is_file():
                    self._approved_saved_files.add(qr_path)

            self._copy_to_clipboard(data.get("message", ""))
            # Open WhatsApp chat in default browser / WhatsApp Desktop
            import webbrowser
            webbrowser.open(data["wa_url"])
            # Open Windows Explorer in the invoice's Outgoing folder
            outgoing_dir = Path(data.get("outgoing_dir") or pdf_path.parent).resolve()
            _open_in_os(outgoing_dir, select_folder=False)
            self.logger.info("Prepared manual WhatsApp share for %s #%s (has_qr=%s)", kind, bill_id, data.get("has_qr"))
            return data
        except Exception as exc:
            self.logger.exception("Manual WhatsApp share preparation failed")
            return {"ok": False, "error": str(exc)}

    def open_export_file(self, file_path: str) -> dict[str, Any]:
        target = Path(str(file_path)).resolve()
        if (not target.is_relative_to(self.exports_dir.resolve()) and target not in self._approved_saved_files) or not target.is_file():
            return {"ok": False, "error": "File is not available."}
        _open_in_os(target, select_folder=False)
        return {"ok": True}

    def open_exports_folder(self, file_path: str = "") -> dict[str, Any]:
        if file_path:
            target = Path(str(file_path)).resolve()
            if (target.is_relative_to(self.exports_dir.resolve()) or target in self._approved_saved_files) and target.exists():
                _open_in_os(target, select_folder=target.is_file())
                return {"ok": True}
        _open_in_os(self.exports_dir, select_folder=False)
        return {"ok": True}

    def _stage_export(self, url_path: str, suggested_filename: str) -> Path:
        if not url_path.startswith("/") or url_path.startswith("//"):
            raise ValueError("Invalid export path.")
        safe_name = Path(suggested_filename or "export.dat").name
        staged_path = (self.exports_dir / safe_name).resolve()
        if staged_path.parent != self.exports_dir:
            raise ValueError("Invalid export destination.")

        req = urllib.request.Request(f"{self.base_url}{url_path}", method="GET")
        with urllib.request.urlopen(req, timeout=20) as resp:
            if resp.status != 200:
                raise RuntimeError(f"Export failed (HTTP {resp.status}).")
            data = resp.read()
        if not data:
            raise RuntimeError("Exported file was empty.")
        staged_path.write_bytes(data)
        return staged_path

    def save_export(self, url_path: str, suggested_filename: str, kind: str = "csv") -> dict[str, Any]:
        """Generate export in approved exports_dir, prompt native Save As, and verify saved file."""
        try:
            staged_path = self._stage_export(url_path, suggested_filename)
            if self.window is None:
                return {"ok": False, "error": "Desktop window is not ready."}

            try:
                import webview
                save_dialog = getattr(getattr(webview, "FileDialog", None), "SAVE", None) or getattr(webview, "SAVE_DIALOG", 30)
            except ImportError:
                save_dialog = 30
            file_types = ("PDF Files (*.pdf)",) if kind == "pdf" else ("CSV Files (*.csv)",)
            downloads = get_downloads_dir()

            chosen = self.window.create_file_dialog(
                save_dialog,
                directory=str(downloads),
                save_filename=staged_path.name,
                file_types=file_types,
            )
            if not chosen:
                return {"ok": False, "cancelled": True}

            dest_raw = chosen[0] if isinstance(chosen, (list, tuple)) else chosen
            dest = Path(str(dest_raw)).resolve()
            shutil.copy2(staged_path, dest)
            if not dest.is_file() or dest.stat().st_size == 0:
                return {"ok": False, "error": "File could not be verified after saving."}

            self._approved_saved_files.add(dest)
            self.logger.info("Saved %s export to %s (%d bytes)", kind.upper(), dest, dest.stat().st_size)
            return {
                "ok": True,
                "cancelled": False,
                "saved_path": str(dest),
                "filename": dest.name,
                "kind": kind,
            }
        except Exception as exc:
            self.logger.exception("Desktop export failed")
            return {"ok": False, "cancelled": False, "error": str(exc)}

    def open_saved_file(self, file_path: str) -> dict[str, Any]:
        target = Path(str(file_path)).resolve()
        if target not in self._approved_saved_files or not target.is_file():
            return {"ok": False, "error": "File is not available."}
        _open_in_os(target, select_folder=False)
        return {"ok": True}

    def open_saved_folder(self, file_path: str) -> dict[str, Any]:
        target = Path(str(file_path)).resolve()
        if target not in self._approved_saved_files or not target.exists():
            return {"ok": False, "error": "Folder is not available."}
        _open_in_os(target, select_folder=True)
        return {"ok": True}


def main() -> int:
    layout = ensure_data_layout()
    logger = _setup_logging(layout["logs_dir"])
    logger.info("Starting %s v%s | DB path: %s", APP_NAME, APP_VERSION, layout["db_path"])

    guard = SingleInstanceGuard(lock_dir=layout["logs_dir"])
    if not guard.acquire():
        _show_error_dialog(
            APP_NAME,
            f"{APP_NAME} is already running.\n\nPlease use the open application window or close it before starting again.",
        )
        return 1

    server: LocalWaitressServer | None = None
    try:
        import app as garage_app
        garage_app.init_db()
        integrity = garage_app.check_db_integrity()
        if integrity != "ok":
            raise RuntimeError(f"Database integrity check failed: {integrity}")
        logger.info("Database initialized and integrity verified at %s", garage_app.DB_PATH)

        server = LocalWaitressServer(garage_app.app, port=0)
        server.start()
        if not server.wait_until_healthy(timeout_seconds=15.0):
            err = server.startup_error or RuntimeError("Local backend did not respond in time.")
            raise RuntimeError(f"Failed to start local application server: {err}")

        import webview
        webview.settings["ALLOW_DOWNLOADS"] = True

        bridge = DesktopBridge(server.base_url, layout["exports_dir"], logger)
        window = webview.create_window(
            f"{APP_NAME} — Garage Management",
            server.base_url,
            width=1280,
            height=820,
            min_size=(960, 640),
            text_select=True,
            js_api=bridge,
        )
        bridge.attach_window(window)
        gui_backend = "edgechromium" if os.name == "nt" else None
        webview.start(gui=gui_backend, private_mode=False)
        return 0
    except Exception as exc:
        logger.exception("Desktop startup failed")
        _show_error_dialog(
            f"{APP_NAME} — Startup Error",
            "The application could not start properly.\n\n"
            f"Details: {exc}\n\n"
            f"Your business data in {layout['data_root']} has not been modified.",
        )
        return 1
    finally:
        if server is not None:
            server.stop()
        guard.release()
        logger.info("Shutdown complete.")


if __name__ == "__main__":
    raise SystemExit(main())
