"""Archive and preload operations for images in a selected Environment cluster."""

from collections.abc import Iterable, Mapping, Sequence
from fnmatch import fnmatch
from pathlib import Path
from tempfile import TemporaryDirectory

from zep_dev.development_environments.chart_sources import ChartRef
from zep_dev.development_environments.helm import application_images
from zep_dev.development_environments.kind import kind, load_image_archive, node_role
from zep_dev.development_environments.target import ExecutionTarget
from zep_dev.errors import ZepDevError
from zep_dev.infrastructure.container_engine import (
    choose_engine,
    pull_missing_images,
    save_image_archive,
)
from zep_dev.infrastructure.execution import execute

DEFAULT_EXCLUDES = (
    "registry.k8s.io/*",
    "docker.io/kindest/*",
    "*/pause*",
    "*pause:*",
    "*kindnet*",
    "*coredns*",
    "*local-path*",
    "import-*",
)


def has_image_tag(ref: str) -> bool:
    name, _, tag = ref.rpartition(":")
    return bool(name and tag) and "/" not in tag


def parse_image_refs(output: str) -> set[str]:
    refs: set[str] = set()
    for line in output.splitlines():
        columns = line.split()
        if not columns:
            continue
        ref = columns[0]
        if ref == "REF" or ref.startswith("sha256:"):
            continue
        if "@sha256:" in ref:
            name, digest = ref.split("@sha256:", maxsplit=1)
            if name and digest:
                refs.add(ref)
            continue
        if has_image_tag(ref):
            refs.add(ref)
    return refs


def select_image_refs(refs: Iterable[str], includes: Sequence[str]) -> list[str]:
    selected = {ref for ref in refs if "@" not in ref and has_image_tag(ref)}
    if includes:
        selected = {
            ref for ref in selected if any(fnmatch(ref, glob) for glob in includes)
        }
    return sorted(
        ref
        for ref in selected
        if not any(fnmatch(ref, pattern) for pattern in DEFAULT_EXCLUDES)
    )


def node_image_refs(target: ExecutionTarget, engine: str) -> dict[str, set[str]]:
    """The image references in each Kubernetes node's containerd, by node."""
    nodes = kind(
        target,
        "get",
        "nodes",
        "--name",
        target.cluster_name,
        engine=engine,
        capture_stdout=True,
    ).stdout.splitlines()
    refs: dict[str, set[str]] = {}
    for node in nodes:
        if node_role(target, node) is None:
            continue  # A load balancer runs no containerd.
        output = execute(
            engine,
            "exec",
            node,
            "ctr",
            "--namespace=k8s.io",
            "images",
            "ls",
            capture_stdout=True,
            skip_resolve=True,
        ).stdout
        refs[node] = parse_image_refs(output)
    return refs


def list_images(
    target: ExecutionTarget, includes: Sequence[str] = (), *, engine: str | None = None
) -> list[str]:
    engine = engine or choose_engine()
    refs = set().union(*node_image_refs(target, engine).values())
    selected = select_image_refs(refs, includes)
    if not selected:
        raise ValueError("no images selected")
    return selected


def normalize_image_ref(ref: str) -> str:
    """The fully qualified name containerd records for a pod's image reference."""
    name, at, digest = ref.partition("@")
    if not at and not has_image_tag(name):
        name = f"{name}:latest"
    domain, slash, _ = name.partition("/")
    if not slash:
        name = f"docker.io/library/{name}"
    elif "." not in domain and ":" not in domain and domain != "localhost":
        name = f"docker.io/{name}"
    return f"{name}{at}{digest}"


def _pull(engine: str, ref: str, registry_config: Path) -> None:
    """Pull on the host with the Registry configuration the kubelet would use."""
    if engine == "podman":
        execute(engine, "pull", f"--authfile={registry_config}", ref, skip_resolve=True)
        return
    # Docker reads only a directory's config.json.
    with TemporaryDirectory(prefix="zep-dev-docker-config-") as directory:
        (Path(directory) / "config.json").symlink_to(registry_config.resolve())
        execute(engine, "--config", directory, "pull", ref, skip_resolve=True)


def preload_application_images(
    target: ExecutionTarget,
    refs: Sequence[ChartRef],
    values: Mapping[str, Mapping[str, object]],
    registry_config: Path,
) -> None:
    """Load the Applications' images into the cluster before their charts install.

    APP_HELM_TIMEOUT then measures readiness, not image downloads. Images every
    node already has are left alone, as the kubelet would. Digest references are
    left to the kubelet: an archive cannot name an image by digest.
    """
    wanted = {
        normalize_image_ref(ref)
        for ref in application_images(target, refs, values)
        if "@" not in ref
    }
    if not wanted:
        return
    engine = choose_engine()
    on_nodes = node_image_refs(target, engine).values()
    on_every_node = set.intersection(*on_nodes) if on_nodes else set()
    missing = sorted(wanted - on_every_node)
    if not missing:
        return
    for ref in missing:
        _pull(engine, ref, registry_config)
    # The operational directory, not /tmp, which is often memory-backed.
    with TemporaryDirectory(prefix="images-", dir=target.directory) as directory:
        archive = Path(directory) / "application-images.tar"
        save_image_archive(engine, archive, missing)
        load_image_archive(target, archive)


def dump_images(
    target: ExecutionTarget, output: Path, includes: Sequence[str] = ()
) -> None:
    engine = choose_engine()
    selected = list_images(target, includes, engine=engine)
    pull_missing_images(engine, selected)
    save_image_archive(engine, output, selected)


def load_images(target: ExecutionTarget, archive: Path) -> None:
    if not archive.is_file() or archive.stat().st_size == 0:
        raise ZepDevError(f"image archive is missing or empty: {archive}")
    load_image_archive(target, archive)
