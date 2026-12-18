"""Local directory names for shell completion."""

from collections.abc import Callable
from pathlib import Path


def matching_directories(
    directory: Path, prefix: str, validate: Callable[[str], str]
) -> list[str]:
    matches = []
    try:
        for entry in directory.iterdir():
            if (
                not entry.name.startswith(prefix)
                or entry.is_symlink()
                or not entry.is_dir()
            ):
                continue
            try:
                matches.append(validate(entry.name))
            except ValueError:
                continue
    except OSError:
        return []
    return sorted(matches)
