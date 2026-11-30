"""Thread-safe runtime logger writing to the user's temp directory."""

from __future__ import annotations

import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional


class LiveSubLogger:
    _lock = threading.Lock()
    _log_path: Path = Path(tempfile.gettempdir()) / "livesub-windows-runtime.log"
    _initialized = False

    @classmethod
    def log_path(cls) -> Path:
        return cls._log_path

    @classmethod
    def log(cls, category: str, message: str) -> None:
        line = f"[{time.time():.3f}] [{category}] {message}\n"
        with cls._lock:
            mode = "a" if cls._initialized else "w"
            cls._initialized = True
            try:
                with cls._log_path.open(mode, encoding="utf-8", errors="replace") as f:
                    f.write(line)
            except OSError:
                pass

    @classmethod
    def reset(cls, custom_path: Optional[Path] = None) -> None:
        with cls._lock:
            if custom_path is not None:
                cls._log_path = custom_path
            cls._initialized = False
            try:
                if cls._log_path.exists():
                    os.remove(cls._log_path)
            except OSError:
                pass
