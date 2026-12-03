"""Kind nodes share the host kernel, so its inotify limits are checked before creation."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.support.fixtures import PrepareKind
from zep_dev.development_environments import kind, lifecycle
from zep_dev.errors import ZepDevError

type Limits = Callable[..., None]


@pytest.fixture
def inotify(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Limits:
    """Point the check at a fake /proc/sys/fs/inotify holding the given values."""

    def write(**values: int) -> None:
        directory = tmp_path / "inotify"
        directory.mkdir(exist_ok=True)
        for name, value in values.items():
            (directory / name).write_text(f"{value}\n", encoding="utf-8")
        monkeypatch.setattr(kind, "INOTIFY_SYSCTLS", directory)

    return write


# Fedora's default. Two nodes and their pods exhaust it, and kube-proxy crash-loops
# with "too many open files", which surfaced as a cnpg operator timeout minutes later.
def test_low_instance_limit_is_refused_with_a_persistent_fix(inotify: Limits) -> None:
    inotify(max_user_watches=487260, max_user_instances=128)
    with pytest.raises(ZepDevError) as raised:
        kind.check_host_inotify_limits()
    message = str(raised.value)
    assert "fs.inotify.max_user_instances is 128" in message
    assert "fs.inotify.max_user_watches is 487260" in message
    assert "/etc/sysctl.d/" in message
    assert "fs.inotify.max_user_instances = 512" in message
    assert "fs.inotify.max_user_watches = 524288" in message
    assert "sudo sysctl --system" in message


def test_suggested_fix_never_lowers_a_limit(inotify: Limits) -> None:
    inotify(max_user_watches=1048576, max_user_instances=128)
    with pytest.raises(ZepDevError) as raised:
        kind.check_host_inotify_limits()
    message = str(raised.value)
    assert "fs.inotify.max_user_watches = 1048576" in message
    assert "max_user_watches is" not in message


def test_sufficient_limits_pass(inotify: Limits) -> None:
    inotify(max_user_watches=524288, max_user_instances=512)
    kind.check_host_inotify_limits()


def test_hosts_without_linux_inotify_sysctls_are_not_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # macOS: Kind nodes run in the engine's VM, whose kernel this machine can't read.
    monkeypatch.setattr(kind, "INOTIFY_SYSCTLS", tmp_path / "absent")
    kind.check_host_inotify_limits()


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("DOCKER_HOST", "tcp://build-host:2376"),
        ("DOCKER_HOST", "ssh://me@build-host"),
        ("CONTAINER_HOST", "ssh://core@127.0.0.1:53211/run/podman/podman.sock"),
    ],
)
def test_a_remote_engine_is_not_checked(
    inotify: Limits, monkeypatch: pytest.MonkeyPatch, variable: str, value: str
) -> None:
    # Its nodes run on another kernel, so this machine's limits say nothing about them.
    inotify(max_user_watches=8192, max_user_instances=128)
    monkeypatch.setenv(variable, value)
    kind.check_host_inotify_limits()


def test_a_local_engine_socket_is_checked(
    inotify: Limits, monkeypatch: pytest.MonkeyPatch
) -> None:
    inotify(max_user_watches=524288, max_user_instances=128)
    monkeypatch.setenv("CONTAINER_HOST", "unix:///run/user/1000/podman/podman.sock")
    with pytest.raises(ZepDevError, match="max_user_instances is 128"):
        kind.check_host_inotify_limits()


def test_low_limits_stop_creation_before_cluster_access(
    inotify: Limits,
    basic_template: dict[str, Any],
    write_template: Callable[[dict[str, Any]], Path],
    prepare_kind: PrepareKind,
) -> None:
    inotify(max_user_watches=524288, max_user_instances=128)
    cluster = prepare_kind()
    with pytest.raises(ZepDevError, match="max_user_instances is 128"):
        lifecycle.create_environment(write_template(basic_template))
    assert cluster.calls == []
