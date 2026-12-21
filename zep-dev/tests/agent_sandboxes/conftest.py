import os
import subprocess
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from tests.support.credentials import write_maven_settings, write_registry_login
from tests.support.git import commit_all, git, init_repository
from tests.support.openshell import (
    ALIAS,
    IMAGE,
    SANDBOX,
    FakeOpenShell,
    sandbox_environment,
)
from tests.support.replace import replace
from zep_dev.agent_sandboxes import (
    openshell,
    openshell_gateway,
    repositories,
    sandbox_image,
)
from zep_dev.agent_sandboxes.spec import (
    SandboxHostPaths,
    SandboxImage,
    sandbox_host_paths,
)


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """No test reads the Developer's HOME, OpenShell CLI config or zep-dev state.

    The state directory is short, because the OpenShell gateway's driver socket under it
    must fit a Unix socket path; pytest's tmp_path does not.
    """
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    for key in ("GITHUB_TOKEN", "NEXUS_USERNAME", "NEXUS_PASSWORD"):
        monkeypatch.delenv(key, raising=False)
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="zd-") as state:
        monkeypatch.setenv("XDG_STATE_HOME", state)
        yield home


@pytest.fixture
def podman_auth(isolated_home: Path) -> Path:
    path = isolated_home / ".config/containers/auth.json"
    write_registry_login(path, password="ghp_secret")
    return path


@pytest.fixture
def maven_settings(isolated_home: Path) -> Path:
    path = isolated_home / ".m2/settings.xml"
    write_maven_settings(path, password="secret")
    return path


@pytest.fixture
def sandboxes_config(isolated_home: Path) -> Path:
    """Where the Developer's sandboxes.yaml goes; tests write it."""
    path = isolated_home / ".config/zep-dev/sandboxes.yaml"
    path.parent.mkdir(parents=True)
    return path


@pytest.fixture(autouse=True)
def isolated_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """Code under test runs git too, and must not read the Developer's config."""
    for key in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(key)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture
def fake_openshell(monkeypatch: pytest.MonkeyPatch) -> FakeOpenShell:
    fake = FakeOpenShell()
    replace(monkeypatch, openshell_gateway.ensure_running)(fake.ensure_running)
    replace(monkeypatch, openshell_gateway.ensure_profiles)(
        lambda gateway, kinds: fake.record(
            "profiles", ",".join(kind.name for kind in kinds)
        )
    )
    replace(monkeypatch, openshell.list_sandboxes)(fake.list_sandboxes)
    replace(monkeypatch, openshell.find_sandbox)(fake.find_sandbox)
    replace(monkeypatch, openshell.provider_names)(fake.provider_names)
    replace(monkeypatch, openshell.create_provider)(fake.create_provider)
    replace(monkeypatch, openshell.create_sandbox)(fake.create_sandbox)
    replace(monkeypatch, openshell.wait_until_ready)(fake.wait_until_ready)
    replace(monkeypatch, openshell.wait_for_vm_startup)(fake.wait_for_vm_startup)
    replace(monkeypatch, openshell.report)(fake.report)
    replace(monkeypatch, openshell.ssh_config)(fake.ssh_config)
    replace(monkeypatch, openshell.delete_sandbox)(fake.delete_sandbox)
    replace(monkeypatch, openshell.profile_ids)(fake.profile_ids)
    replace(monkeypatch, openshell.export_profile)(fake.export_profile)
    replace(monkeypatch, openshell.import_profile)(fake.import_profile)
    replace(monkeypatch, openshell.update_profile)(fake.update_profile)
    replace(monkeypatch, openshell.delete_profile)(fake.delete_profile)
    replace(monkeypatch, openshell.delete_provider)(fake.delete_provider)
    replace(monkeypatch, openshell.sandbox_providers)(fake.sandbox_providers)
    replace(monkeypatch, openshell.attach_provider)(fake.attach_provider)
    replace(monkeypatch, openshell.detach_provider)(fake.detach_provider)
    replace(monkeypatch, sandbox_image.resolve)(
        lambda ref: SandboxImage(ref=ref, id=IMAGE.id)
    )
    return fake


@pytest.fixture
def operational_paths(isolated_home: Path) -> SandboxHostPaths:
    """Sandbox hcs-auth's operational directory, holding OpenShell's SSH config for it."""
    paths = sandbox_host_paths(os.environ, SANDBOX)
    paths.directory.mkdir(parents=True)
    paths.ssh_config.write_text(f"Host {ALIAS}\n    User sandbox\n")
    return paths


@pytest.fixture
def sandbox_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The Sandbox as a local directory: its repositories are plain paths; its scripts run here."""
    home = tmp_path / "sandbox"
    home.mkdir()

    def run_locally(
        paths: SandboxHostPaths, alias: str, script: str, *args: str
    ) -> str:
        return subprocess.run(
            ["sh", "-c", script, "sh", *args],
            cwd=home,
            env=sandbox_environment(home),
            text=True,
            capture_output=True,
            check=True,
        ).stdout

    replace(monkeypatch, repositories.run_in_sandbox)(run_locally)
    replace(monkeypatch, repositories.sandbox_url)(
        lambda alias, name: str(home / "git" / name)
    )
    return home


@pytest.fixture
def fail_fetches(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """Makes zep-dev's later git fetches refuse the local transport the test's Sandbox is reached by."""

    def fail() -> None:
        replace(monkeypatch, repositories.ssh_environment)(
            lambda paths: {"PATH": "/usr/bin:/bin", "GIT_ALLOW_PROTOCOL": "ssh"}
        )

    return fail


@pytest.fixture
def host_repository(isolated_home: Path) -> Path:
    """~/git/hosting-capacity-service on will-auth, with an identity, a GitHub origin and a tag."""
    repository = init_repository(isolated_home / "git" / "hosting-capacity-service")
    git("config", "user.name", "Will", cwd=repository)
    git("config", "user.email", "will@example.org", cwd=repository)
    git(
        "remote",
        "add",
        "origin",
        "git@github.com:zepben/hosting-capacity-service.git",
        cwd=repository,
    )
    (repository / "README.md").write_text("HCS\n")
    commit_all(repository, "Initial")
    git("tag", "-a", "v1.0.0", "-m", "v1.0.0", cwd=repository)
    git("switch", "-q", "-c", "will-auth", cwd=repository)
    (repository / "auth.py").write_text("token = None\n")
    commit_all(repository, "Start token auth")
    return repository
