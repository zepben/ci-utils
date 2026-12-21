"""zep-dev's own OpenShell gateway: installed, configured, registered and started on demand."""

import os
import socket
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterable, Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from pathlib import Path

from zep_dev.agent_sandboxes import openshell
from zep_dev.agent_sandboxes.host_files import write_private_file
from zep_dev.agent_sandboxes.openshell import Gateway
from zep_dev.agent_sandboxes.providers import ProviderKind
from zep_dev.agent_sandboxes.resources import resource
from zep_dev.errors import ZepDevError
from zep_dev.infrastructure import tool_installation

NAME = "zep-dev"
PORT = 17680
ENDPOINT = f"https://127.0.0.1:{PORT}"
_START_TIMEOUT_SECONDS = 30
# The OpenShell gateway binds its Podman driver at
# $XDG_STATE_HOME/openshell/run/podman/<6 characters>/driver.sock (S0.2).
_DRIVER_SOCKET = "openshell/run/podman/xxxxxx/driver.sock"
_SUN_PATH_MAX = 107

# Not execute(), which waits: the OpenShell gateway must outlive this command.
# A module attribute so tests replace it.
spawn = subprocess.Popen
PROC = Path("/proc")

type Progress = Callable[[str], None]


@dataclass(frozen=True)
class GatewayPaths:
    bin_dir: Path
    hash_dir: Path
    state_dir: Path
    registration_dir: Path

    @property
    def tls_dir(self) -> Path:
        return self.state_dir / "tls"

    @property
    def config(self) -> Path:
        return self.state_dir / "gateway.toml"

    @property
    def log(self) -> Path:
        return self.state_dir / "gateway.log"

    @property
    def pid_file(self) -> Path:
        return self.state_dir / "gateway.pid"


def gateway_paths(environ: Mapping[str, str]) -> GatewayPaths:
    home = Path(environ["HOME"])
    state_home = Path(environ.get("XDG_STATE_HOME") or home / ".local/state")
    config_home = Path(environ.get("XDG_CONFIG_HOME") or home / ".config")
    install_dir = home / ".local/share/zep-dev/openshell" / openshell.VERSION
    paths = GatewayPaths(
        bin_dir=install_dir / "bin",
        hash_dir=install_dir / "hash",
        state_dir=state_home / "zep-dev/openshell",
        registration_dir=config_home / "openshell/gateways" / NAME,
    )
    socket_path = str(paths.state_dir / _DRIVER_SOCKET)
    if len(socket_path.encode()) > _SUN_PATH_MAX:
        raise ZepDevError(
            f"The OpenShell gateway's driver socket would be {socket_path}, longer than"
            f" the {_SUN_PATH_MAX} bytes a Unix socket allows; use a shorter HOME"
            " or XDG_STATE_HOME"
        )
    return paths


def gateway_environment(
    paths: GatewayPaths, environ: Mapping[str, str]
) -> dict[str, str]:
    """Everything the OpenShell gateway reads, so the caller's OPENSHELL_* settings never reach it."""
    uid = os.getuid()
    passed = {
        name: environ[name] for name in ("HOME", "CONTAINER_HOST") if name in environ
    }
    return passed | {
        "PATH": "/usr/bin:/bin",
        "XDG_RUNTIME_DIR": environ.get("XDG_RUNTIME_DIR", f"/run/user/{uid}"),
        "XDG_CONFIG_HOME": str(paths.state_dir / "config"),
        "XDG_STATE_HOME": str(paths.state_dir),
        "OPENSHELL_GATEWAY_CONFIG": str(paths.config),
        "OPENSHELL_GATEWAY_CONFIG_DIR": "",
        "OPENSHELL_LOCAL_TLS_DIR": str(paths.tls_dir),
        "OPENSHELL_DB_URL": f"sqlite://{paths.state_dir / 'openshell.db'}",
        "OPENSHELL_TELEMETRY_ENABLED": "false",
    }


def answers() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=1):
            return True
    except ConnectionRefusedError:
        return False
    except OSError as error:
        raise ZepDevError(
            f"Cannot check the OpenShell gateway at {ENDPOINT}: {error}"
        ) from error


def ensure_running(progress: Progress) -> Gateway:
    """Report only what it does, so a running gateway prints nothing."""
    paths = gateway_paths(os.environ)
    tool_installation.install_tools(
        openshell.OPENSHELL_TOOLS,
        paths.bin_dir,
        paths.hash_dir,
        _download_notice(progress),
    )
    gateway = Gateway(NAME, paths.bin_dir)
    if not answers():
        _prepare(paths, progress)
        _start(paths, progress)
    _check_version(gateway, paths)
    return gateway


def _download_notice(progress: Progress) -> tool_installation.Progress:
    """install_tools calls this only when it downloads a tool, again on each retry."""

    def notice(
        label: str, length: int | None
    ) -> AbstractContextManager[Callable[[int], object]]:
        progress(f"Downloading {label} {openshell.VERSION}")
        return nullcontext(lambda _bytes: None)

    return notice


def _prepare(paths: GatewayPaths, progress: Progress) -> None:
    paths.state_dir.mkdir(parents=True, exist_ok=True)
    if not (paths.tls_dir / "ca.crt").is_file():
        # Sandboxes reach the OpenShell gateway as host.openshell.internal. Run in the
        # gateway's environment: generate-certs also registers a CLI gateway named
        # "openshell" in $XDG_CONFIG_HOME.
        openshell.run_quiet(
            str(paths.bin_dir / "openshell-gateway"),
            "generate-certs",
            "--output-dir",
            str(paths.tls_dir),
            "--server-san",
            "host.openshell.internal",
            env=gateway_environment(paths, os.environ),
        )
    # Written on every start, so a changed gateway.toml applies when the gateway next starts.
    paths.config.write_text(resource("gateway.toml").read_text())
    if not (paths.registration_dir / "metadata.json").is_file():
        _register(paths, progress)


def _register(paths: GatewayPaths, progress: Progress) -> None:
    """Register the OpenShell gateway for the OpenShell CLI, which also makes it the active one."""
    progress(
        f"Registering the OpenShell gateway {NAME} with the OpenShell CLI,"
        " which makes it the active gateway"
    )
    mtls = paths.registration_dir / "mtls"
    mtls.mkdir(mode=0o700, parents=True, exist_ok=True)
    mtls.chmod(0o700)
    for source, target in (
        ("ca.crt", "ca.crt"),
        ("client/tls.crt", "tls.crt"),
        ("client/tls.key", "tls.key"),
    ):
        write_private_file(mtls / target, (paths.tls_dir / source).read_bytes())
    openshell.run_quiet(
        str(paths.bin_dir / "openshell"),
        "gateway",
        "add",
        ENDPOINT,
        "--local",
        "--name",
        NAME,
    )


def _start(paths: GatewayPaths, progress: Progress) -> None:
    progress(
        f"Starting the OpenShell gateway {NAME} on {ENDPOINT}; it keeps running"
        f" in the background, log: {paths.log}"
    )
    with paths.log.open("ab") as log:
        process = spawn(
            [
                str(paths.bin_dir / "openshell-gateway"),
                "--name",
                NAME,
                "--port",
                str(PORT),
            ],
            env=gateway_environment(paths, os.environ),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    paths.pid_file.write_text(f"{process.pid}\n")
    deadline = time.monotonic() + _START_TIMEOUT_SECONDS
    while not answers():
        if process.poll() is not None or time.monotonic() >= deadline:
            raise ZepDevError(
                f"The OpenShell gateway did not start on {ENDPOINT}; see {paths.log}"
            )
        time.sleep(0.5)


def _check_version(gateway: Gateway, paths: GatewayPaths) -> None:
    try:
        running = openshell.status(gateway).version
    except ZepDevError as error:
        # Not proven: the usual cause is a gateway whose certificates are another HOME's.
        raise ZepDevError(
            f"Something answers on {ENDPOINT}, but zep-dev cannot talk to it with this"
            " HOME's certificates: probably an OpenShell gateway started from another"
            f" HOME holds port {PORT} (see `ss -ltnp 'sport = :{PORT}'`)."
            f" OpenShell said:\n{error}"
        ) from error
    if running != openshell.VERSION:
        raise ZepDevError(
            f"OpenShell gateway {running} is running on {ENDPOINT}"
            f" (pid {_gateway_pid(paths)}); zep-dev needs {openshell.VERSION}."
            " Stop it, then run this again"
        )


def _gateway_pid(paths: GatewayPaths) -> str:
    """The pid zep-dev recorded when it started the OpenShell gateway, if that still runs one."""
    pid = paths.pid_file.read_text().strip() if paths.pid_file.is_file() else ""
    cmdline = PROC / pid / "cmdline"
    if (
        pid.isdigit()
        and cmdline.is_file()
        and b"openshell-gateway" in cmdline.read_bytes()
    ):
        return pid
    return "unknown"


def ensure_profiles(gateway: Gateway, kinds: Iterable[ProviderKind]) -> None:
    """Only a successful catalogue lookup can establish that a profile needs importing."""
    existing = openshell.profile_ids(gateway)
    for kind in kinds:
        profile, document = kind.profile()
        if profile in existing:
            continue
        with tempfile.TemporaryDirectory(prefix="zep-dev-profile-") as directory:
            path = Path(directory) / f"{kind.name}-provider-profile.yaml"
            path.write_text(document)
            openshell.import_profile(gateway, path)
