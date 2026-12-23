"""Single-instance enforcement using Windows named mutex (with POSIX lock fallback)."""
from __future__ import annotations

import os
from pathlib import Path


class SingleInstanceGuard:
    """Prevent simultaneous duplicate instances of SwarnaGowriAutoWorld."""

    def __init__(self, mutex_name: str = "Local\\SwarnaGowriAutoWorld_SingleInstance", lock_dir: Path | None = None) -> None:
        self.mutex_name = mutex_name
        self.lock_dir = lock_dir
        self._handle = None
        self._lock_fh = None
        self.acquired = False

    def acquire(self) -> bool:
        if os.name == "nt":
            try:
                import ctypes
                kernel32 = ctypes.windll.kernel32
                handle = kernel32.CreateMutexW(None, True, self.mutex_name)
                last_err = kernel32.GetLastError()
                # ERROR_ALREADY_EXISTS = 183
                if not handle or last_err == 183:
                    if handle:
                        kernel32.CloseHandle(handle)
                    self.acquired = False
                    return False
                self._handle = handle
                self.acquired = True
                return True
            except Exception:
                return False

        # POSIX fallback for macOS/Linux development testing
        fh = None
        try:
            import fcntl
            lock_path = (self.lock_dir or Path("/tmp")) / "swarna_gowri_autoworld.lock"
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            fh = lock_path.open("w")
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fh.write(str(os.getpid()))
            fh.flush()
            self._lock_fh = fh
            self.acquired = True
            return True
        except OSError:
            if fh is not None:
                try:
                    fh.close()
                except OSError:
                    pass
            self.acquired = False
            return False

    def release(self) -> None:
        if os.name == "nt" and self._handle:
            try:
                import ctypes
                ctypes.windll.kernel32.ReleaseMutex(self._handle)
                ctypes.windll.kernel32.CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None
        if self._lock_fh:
            try:
                import fcntl
                fcntl.flock(self._lock_fh.fileno(), fcntl.LOCK_UN)
                self._lock_fh.close()
            except Exception:
                pass
            self._lock_fh = None
        self.acquired = False
