import json
from pathlib import Path

import pytest

from tests.support.credentials import write_registry_login
from zep_dev.infrastructure import registry


@pytest.mark.parametrize("present", [(0, 1, 2), (1, 2), (2,), ()])
def test_registry_discovery_preserves_helm_containers_docker_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, present: tuple[int, ...]
) -> None:
    candidates = tuple(tmp_path / str(index) for index in range(3))
    monkeypatch.setattr(registry, "REGISTRY_CONFIG_PATHS", candidates)
    for index in present:
        candidates[index].write_text("{}")

    expected = candidates[present[0]] if present else None
    assert registry.resolve_registry_config() == expected


def test_registry_candidates_retain_the_existing_locations() -> None:
    home = Path.home()
    assert registry.REGISTRY_CONFIG_PATHS == (
        home / ".config/helm/registry/config.json",
        home / ".config/containers/auth.json",
        home / ".docker/config.json",
    )


@pytest.mark.parametrize(
    "auth", [123, {"token": "private-value"}], ids=["number", "mapping"]
)
def test_invalid_registry_credentials_are_rejected_without_exposing_values(
    tmp_path: Path, auth: object
) -> None:
    path = tmp_path / "auth.json"
    path.write_text(json.dumps({"auths": {"ghcr.io": {"auth": auth}}}))
    with pytest.raises(
        ValueError, match="invalid container registry configuration"
    ) as failure:
        registry.resolve_registry_login("ghcr.io", (path,))
    assert "private-value" not in str(failure.value)
    assert failure.value.__cause__ is not None
    assert failure.value.__cause__.__traceback__ is not None
    assert "private-value" not in str(failure.value.__cause__)


def test_registry_login_uses_first_matching_entry_and_preserves_password_colons(
    tmp_path: Path,
) -> None:
    first, second, third = (tmp_path / name for name in ("first", "second", "third"))
    write_registry_login(first, registry="example.org", password="unrelated")
    write_registry_login(second, username="developer", password="token:with:colons")
    write_registry_login(third, password="later")

    login = registry.resolve_registry_login("ghcr.io", (first, second, third))

    assert login.source == second
    assert login.username == "developer"
    assert login.password.get_secret_value() == "token:with:colons"


@pytest.mark.parametrize(
    ("contents", "reason"),
    [
        (b"bad-secret", "invalid container registry configuration"),
        (b"bad-secret\xff", "invalid UTF-8"),
        (b'{"auths":{"ghcr.io":{"auth":"bad-secret"}}}', "invalid credential"),
        (b'{"auths":{"ghcr.io":{}}}', "no inline auth value"),
    ],
)
def test_login_errors_identify_the_file_and_reason_without_exposing_contents(
    tmp_path: Path, contents: bytes, reason: str
) -> None:
    path = tmp_path / "auth.json"
    path.write_bytes(contents)

    with pytest.raises(ValueError, match=reason) as error:
        registry.resolve_registry_login("ghcr.io", (path,))

    assert str(path) in str(error.value)
    assert "bad-secret" not in str(error.value)
