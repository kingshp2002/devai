"""Atomic file writes.

A direct ``Path.write_text`` truncates the file first, so a crash or a full disk
leaves an empty or half-written file.  These helpers write a sibling temporary
file and rename it into place: the target is either the old content or the new
content, never something in between.
"""

from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path


def atomic_write_text(target: Path, text: str, *, encoding: str = "utf-8") -> None:
    """Write ``text`` to ``target`` atomically, keeping the existing file mode."""
    target = Path(target)
    directory = target.parent
    previous_mode: int | None = None
    try:
        previous_mode = stat.S_IMODE(target.stat().st_mode)
    except OSError:
        previous_mode = None

    handle_fd, temp_name = tempfile.mkstemp(
        dir=str(directory), prefix=f".{target.name}.", suffix=".devai-tmp"
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(handle_fd, "w", encoding=encoding, newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if previous_mode is not None:
            os.chmod(temp_path, previous_mode)
        os.replace(temp_path, target)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
