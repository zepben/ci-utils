"""The XDG cache directory, shared by the bounded contexts and managed tools.

https://specifications.freedesktop.org/basedir-spec/latest/
"""

import os
from pathlib import Path


def cache_home() -> Path:
    configured = os.environ.get("XDG_CACHE_HOME")
    base = Path(configured) if configured else Path.home() / ".cache"
    if not base.is_absolute():
        raise ValueError("XDG_CACHE_HOME must be an absolute path")
    return base
