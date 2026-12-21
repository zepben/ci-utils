import sys
from collections.abc import Callable

import pytest


def replace[F: Callable[..., object]](
    monkeypatch: pytest.MonkeyPatch, real: F
) -> Callable[[F], None]:
    """Replace a module function with a fake of the same signature: replace(mp, real)(fake).

    Curried so that mypy takes the signature from `real` alone. With `fake` as a second
    argument of type F, mypy would solve F to a type both satisfy and accept any fake.

    Only for functions the code under test calls through their module (`module.f()`);
    for an imported name, patch the importer with `monkeypatch.setattr`.
    """

    def install(fake: F) -> None:
        monkeypatch.setattr(sys.modules[real.__module__], real.__name__, fake)

    return install
