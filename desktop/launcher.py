"""Native Windows desktop launcher using PyWebView (Edge WebView2) and Waitress."""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from desktop.instance_manager import SingleInstanceGuard
from desktop.paths import ensure_data_layout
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


def main() -> int:
    layout = ensure_data_layout()
    logger = _setup_logging(layout["logs_dir"])
    logger.info("Starting %s v%s", APP_NAME, APP_VERSION)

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
        server = LocalWaitressServer(garage_app.app, port=0)
        server.start()
        if not server.wait_until_healthy(timeout_seconds=15.0):
            err = server.startup_error or RuntimeError("Local backend did not respond in time.")
            raise RuntimeError(f"Failed to start local application server: {err}")

        import webview
        window = webview.create_window(
            f"{APP_NAME} — Garage Management",
            server.base_url,
            width=1280,
            height=820,
            min_size=(960, 640),
            text_select=True,
        )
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
