"""Operational files owned by the Developer, never the Sandbox."""

import tempfile
from pathlib import Path

from zep_dev.errors import ZepDevError


def write_private_file(path: Path, contents: bytes) -> None:
    """Create with private permissions and replace only after the complete file is on disk."""
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, delete_on_close=False
        ) as pending:
            pending.write(contents)
            pending.close()
            Path(pending.name).replace(path)
    except OSError as error:
        raise ZepDevError(f"Cannot write {path}: {error}") from error
