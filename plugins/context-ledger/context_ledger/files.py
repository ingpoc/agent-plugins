"""Small stdlib-only file operations shared with the bootstrap."""
import os
import stat
import tempfile
from pathlib import Path


def read_regular(path: Path) -> str:
    # Opening a FIFO for reading can block before the CLI error handler runs.
    if not stat.S_ISREG(path.lstat().st_mode):
        raise OSError("expected a regular file")
    return path.read_text(encoding="utf-8")


def write_private(path: Path, text: str) -> None:
    """Publish a complete owner-only file without following a planted temp link."""
    handle = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(handle.name)
    try:
        with handle:
            handle.write(text.encode("utf-8"))
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
