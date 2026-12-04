"""Kind cluster operations with Environment-specific execution files."""

import json
import logging
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from ipaddress import IPv4Address, ip_address
from pathlib import Path
from tempfile import NamedTemporaryFile

import yaml
from pydantic import BaseModel, ConfigDict, TypeAdapter

from zep_dev.development_environments.target import (
    ExecutionTarget,
    kubernetes_environment,
)
from zep_dev.development_environments.templates import KindConfig, KindMount, KindNode
from zep_dev.errors import ZepDevError
from zep_dev.infrastructure.container_engine import choose_engine
from zep_dev.infrastructure.execution import CommandResult, execute

LOG = logging.getLogger(__name__)

# Kubelet authenticates image pulls with the registry credentials in this file.
KUBELET_REGISTRY_CONFIG = "/var/lib/kubelet/config.json"


@dataclass(frozen=True)
class HostMount:
    """A host path bind-mounted into every worker, or into every node."""

    host_path: Path
    node_path: str
    read_only: bool = False
    every_node: bool = False


def registry_config_mount(registry_config: Path) -> HostMount:
    """Make every node's kubelet pull images with the caller's registry credentials."""
    # A remote container engine resolves host paths itself, where a symlink such as
    # ~/.config/containers/auth.json may not exist; its target must.
    return HostMount(
        registry_config.resolve(),
        KUBELET_REGISTRY_CONFIG,
        read_only=True,
        every_node=True,
    )


# Kind nodes are containers on the host kernel, so every pod in every node counts
# against the host's per-user inotify limits. Below these (kind's documented values,
# https://kind.sigs.k8s.io/docs/user/known-issues/#pod-errors-due-to-too-many-open-files)
# kube-proxy and others crash-loop with "too many open files", which surfaces much
# later as an unrelated readiness timeout.
INOTIFY_SYSCTLS = Path("/proc/sys/fs/inotify")
INOTIFY_MINIMUMS = {"max_user_watches": 524288, "max_user_instances": 512}


def check_host_inotify_limits() -> None:
    """Refuse to continue when the host's inotify limits are too low for Kind."""
    if not INOTIFY_SYSCTLS.is_dir():
        return
    current = {name: _read_sysctl(INOTIFY_SYSCTLS / name) for name in INOTIFY_MINIMUMS}
    low = {
        name: value
        for name, value in current.items()
        if value is not None and value < INOTIFY_MINIMUMS[name]
    }
    if not low:
        return
    found = "; ".join(
        f"fs.inotify.{name} is {value} (Kind needs at least {INOTIFY_MINIMUMS[name]})"
        for name, value in low.items()
    )
    settings = "\n".join(
        f"fs.inotify.{name} = {max(minimum, current[name] or 0)}"
        for name, minimum in INOTIFY_MINIMUMS.items()
    )
    raise ZepDevError(
        f"This machine's inotify limits are too low for Kind: {found}. Kind nodes "
        'share this kernel, and pods such as kube-proxy fail with "too many open '
        'files". To raise the limits now and automatically on every boot, run:\n\n'
        "sudo tee /etc/sysctl.d/99-zep-dev-kind.conf >/dev/null <<'EOF'\n"
        f"{settings}\n"
        "EOF\n"
        "sudo sysctl --system"
    )


def _read_sysctl(path: Path) -> int | None:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None  # Unreadable is unknown, not too low.


def kind(
    target: ExecutionTarget,
    *args: str,
    engine: str | None = None,
    capture_stdout: bool = False,
    timeout: float | None = None,
) -> CommandResult:
    child_env = kubernetes_environment(target)
    child_env["KIND_EXPERIMENTAL_PROVIDER"] = engine or choose_engine()
    return execute(
        "kind",
        *args,
        capture_stdout=capture_stdout,
        env=child_env,
        timeout=timeout,
    )


def cluster_exists(target: ExecutionTarget) -> bool:
    clusters = kind(target, "get", "clusters", "--quiet", capture_stdout=True)
    return target.cluster_name in clusters.stdout.splitlines()


def list_clusters() -> list[str]:
    """Return cluster names reported by the local Kind provider."""
    result = execute(
        "kind",
        "get",
        "clusters",
        "--quiet",
        capture_stdout=True,
        env={**os.environ, "KIND_EXPERIMENTAL_PROVIDER": choose_engine()},
    )
    return result.stdout.splitlines()


def mounts_for_node(mounts: Sequence[HostMount], role: str) -> list[HostMount]:
    return [mount for mount in mounts if mount.every_node or role == "worker"]


def render_kind_config(config: KindConfig, mounts: Sequence[HostMount] = ()) -> str:
    rendered = config.model_copy(deep=True)
    if not rendered.nodes and any(mount.every_node for mount in mounts):
        # Name Kind's default single node so it can carry mounts.
        rendered.nodes = [KindNode(role="control-plane")]
    if not any(node.role == "worker" for node in rendered.nodes) and any(
        not mount.every_node for mount in mounts
    ):
        raise ValueError("host mounts require at least one worker node")
    if len({mount.node_path for mount in mounts}) != len(mounts):
        raise ValueError("host mount destinations must be unique")
    for node in rendered.nodes:
        node_mounts = mounts_for_node(mounts, node.role)
        if not node_mounts:
            continue
        destinations = {mount.node_path for mount in node_mounts}
        for native in node.extraMounts:
            if native.containerPath in destinations:
                raise ValueError(
                    f"{node.role} mount collides with native Kind extraMount: "
                    f"{native.containerPath}"
                )
        node.extraMounts = [
            *node.extraMounts,
            *(
                KindMount(
                    hostPath=str(mount.host_path),
                    containerPath=mount.node_path,
                    readOnly=mount.read_only,
                )
                for mount in node_mounts
            ),
        ]
    return yaml.safe_dump(
        rendered.model_dump(exclude_unset=True), default_flow_style=False
    )


def create_cluster(target: ExecutionTarget, config: str) -> None:
    target.directory.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        prefix="kind-config-",
        suffix=".yaml",
        dir=target.directory,
    ) as file:
        file.write(config)
        file.flush()
        kind(
            target,
            "create",
            "cluster",
            "--name",
            target.cluster_name,
            "--config",
            file.name,
            "--kubeconfig",
            str(target.kubeconfig),
        )


def export_kubeconfig(target: ExecutionTarget) -> None:
    target.directory.mkdir(parents=True, exist_ok=True)
    result = kind(
        target,
        "export",
        "kubeconfig",
        "--name",
        target.cluster_name,
        "--kubeconfig",
        str(target.kubeconfig),
        capture_stdout=True,
    )
    if result.stdout:
        print(result.stdout, file=sys.stderr, end="")


def delete_cluster(target: ExecutionTarget) -> None:
    kind(target, "delete", "cluster", "--name", target.cluster_name)


def inspect_bind_mounts(
    worker: str, *, engine: str | None = None
) -> set[tuple[str, str, bool]]:
    engine = engine or choose_engine()
    result = execute(
        engine,
        "inspect",
        worker,
        "--format",
        "{{json .Mounts}}",
        skip_resolve=True,
        capture_stdout=True,
    )
    mounts: object = json.loads(result.stdout)
    if not isinstance(mounts, list):
        raise RuntimeError(f"{engine} inspect returned invalid mounts for {worker}")
    bind_mounts: set[tuple[str, str, bool]] = set()
    for mount in mounts:
        if not isinstance(mount, dict) or mount.get("Type") != "bind":
            continue
        source = mount.get("Source")
        destination = mount.get("Destination")
        writable = mount.get("RW")
        if not isinstance(source, str) or not isinstance(destination, str):
            raise RuntimeError(
                f"{engine} inspect returned invalid bind mount for {worker}"
            )
        if not isinstance(writable, bool):
            raise RuntimeError(f"{engine} inspect omitted bind mount mode for {worker}")
        bind_mounts.add((str(Path(source).resolve()), destination, not writable))
    return bind_mounts


def node_role(target: ExecutionTarget, node: str) -> str | None:
    """The role in a Kind node name, such as zep-dev-x-worker2; None for a load balancer."""
    role = node.removeprefix(f"{target.cluster_name}-").rstrip("0123456789")
    return role if role in ("control-plane", "worker") else None


def validate_existing_node_mounts(
    target: ExecutionTarget, mounts: Sequence[HostMount]
) -> None:
    engine = choose_engine()
    nodes = kind(
        target,
        "get",
        "nodes",
        "--name",
        target.cluster_name,
        engine=engine,
        capture_stdout=True,
    ).stdout.splitlines()
    roles = {node: node_role(target, node) for node in nodes}
    if "worker" not in roles.values() and any(not m.every_node for m in mounts):
        raise ZepDevError("host mounts require at least one worker node")
    for node, role in roles.items():
        if role is None:
            continue
        expected = {
            (str(m.host_path.resolve()), m.node_path, m.read_only)
            for m in mounts_for_node(mounts, role)
        }
        destinations = {node_path for _, node_path, _ in expected}
        actual = {
            pair
            for pair in inspect_bind_mounts(node, engine=engine)
            if pair[1] in destinations
        }
        if actual != expected:
            raise ZepDevError(f"node {node} mounts differ from requested mounts")


def workload_nodes(target: ExecutionTarget) -> list[str]:
    """Kind workers, or its control-plane nodes when there are no workers.

    Use Kind's topology, not Kubernetes readiness or transient scheduling taints.
    """
    nodes = kind(
        target, "get", "nodes", "--name", target.cluster_name, capture_stdout=True
    ).stdout.splitlines()
    workers = [node for node in nodes if node_role(target, node) == "worker"]
    selected = workers or [
        node for node in nodes if node_role(target, node) == "control-plane"
    ]
    if not selected:
        raise ZepDevError(f"Kind cluster {target.cluster_name!r} has no workload nodes")
    return selected


def load_image_archive(
    target: ExecutionTarget, archive: Path, nodes: Sequence[str]
) -> None:
    """Import an image archive into the explicitly selected nodes."""
    if not nodes:
        raise ValueError("image archive loading requires at least one target node")
    kind(
        target,
        "load",
        "image-archive",
        str(archive),
        "--name",
        target.cluster_name,
        "--nodes",
        ",".join(nodes),
    )


@dataclass(frozen=True)
class PublishedPort:
    node: str
    node_port: int
    address: str


# Kind publishes the API server on every control plane; the kubeconfig addresses it.
_API_SERVER_PORT = 6443
# A wildcard binding also listens on loopback.
_IPV4_WILDCARD = IPv4Address("0.0.0.0")
_IPV4_LOOPBACK = IPv4Address("127.0.0.1")


class _PortBinding(BaseModel):
    model_config = ConfigDict(strict=True)

    HostIp: str
    HostPort: str


_PORT_BINDINGS = TypeAdapter(dict[str, list[_PortBinding] | None])


def observe_published_ports(target: ExecutionTarget) -> list[PublishedPort]:
    engine = choose_engine()
    nodes = kind(
        target,
        "get",
        "nodes",
        "--name",
        target.cluster_name,
        engine=engine,
        capture_stdout=True,
        timeout=15,
    ).stdout.splitlines()
    if not nodes:
        raise ValueError(f"Kind returned no nodes for {target.cluster_name}")
    ports: list[PublishedPort] = []
    for node in nodes:
        result = execute(
            engine,
            "inspect",
            node,
            "--format",
            "{{json .NetworkSettings.Ports}}",
            skip_resolve=True,
            capture_stdout=True,
            timeout=15,
        )
        try:
            bindings = _PORT_BINDINGS.validate_json(result.stdout)
            for key, addresses in bindings.items():
                port, protocol = key.split("/")
                node_port = int(port)
                if protocol != "tcp" or node_port == _API_SERVER_PORT:
                    continue
                for address in addresses or []:
                    host_ip = ip_address(address.HostIp)
                    if host_ip == _IPV4_WILDCARD:
                        host_ip = _IPV4_LOOPBACK
                    if isinstance(host_ip, IPv4Address) and host_ip.is_loopback:
                        ports.append(
                            PublishedPort(
                                node, node_port, f"{host_ip}:{int(address.HostPort)}"
                            )
                        )
                    else:
                        LOG.warning(
                            "Ignoring unsupported binding on %s: %s -> %s:%s",
                            node,
                            key,
                            address.HostIp,
                            address.HostPort,
                        )
        except ValueError as error:
            raise ValueError(
                f"{engine} returned invalid port mappings for {node}"
            ) from error
    return ports
