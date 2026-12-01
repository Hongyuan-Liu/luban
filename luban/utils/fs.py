"""Atomic filesystem write helpers with fsync and safe temp-file cleanup."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


def atomic_write_text(
    path: Path,
    content: str,
    *,
    mode: int | None = None,
    prefix: str | None = None,
) -> None:
    """Atomically write UTF-8 *content* to *path* using mkstemp + fsync + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_prefix = prefix or f".{path.name}."
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=tmp_prefix, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


__all__ = ["atomic_write_text"]
