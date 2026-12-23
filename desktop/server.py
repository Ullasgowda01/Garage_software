"""Embedded Waitress WSGI server bound exclusively to 127.0.0.1."""
from __future__ import annotations

import socket
import threading
import time
import urllib.request
from typing import Any


def find_free_loopback_port(preferred: int = 0) -> int:
    """Bind to 127.0.0.1 on an ephemeral port (or preferred if free) and return it."""
    if preferred:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", preferred)) != 0:
                return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class LocalWaitressServer:
    """Runs the Flask WSGI app inside Waitress on 127.0.0.1 only."""

    def __init__(self, wsgi_app: Any, port: int = 0, threads: int = 6) -> None:
        self.wsgi_app = wsgi_app
        self.host = "127.0.0.1"
        self.port = find_free_loopback_port(port)
        self.threads = threads
        self._server = None
        self._thread: threading.Thread | None = None
        self.startup_error: BaseException | None = None

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self) -> None:
        from waitress import create_server

        def _run() -> None:
            try:
                self._server = create_server(
                    self.wsgi_app,
                    host=self.host,
                    port=self.port,
                    threads=self.threads,
                    ident="SwarnaGowriAutoWorld",
                )
                self._server.run()
            except BaseException as exc:
                self.startup_error = exc

        self._thread = threading.Thread(target=_run, name="WaitressServer", daemon=True)
        self._thread.start()

    def wait_until_healthy(self, timeout_seconds: float = 15.0) -> bool:
        deadline = time.monotonic() + timeout_seconds
        health_url = f"{self.base_url}/health"
        while time.monotonic() < deadline:
            if self.startup_error is not None:
                return False
            try:
                with urllib.request.urlopen(health_url, timeout=1.5) as resp:
                    if resp.status == 200:
                        return True
            except Exception:
                time.sleep(0.15)
        return False

    def stop(self) -> None:
        if self._server is not None:
            try:
                self._server.close()
            except Exception:
                pass
            self._server = None
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=3.0)
            self._thread = None
