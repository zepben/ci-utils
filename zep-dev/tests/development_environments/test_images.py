from pathlib import Path

import pytest

from tests.support.execution import FakeExecute, FakeExecuteFactory, option_value
from zep_dev.development_environments import images, kind
from zep_dev.development_environments.target import ExecutionTarget
from zep_dev.errors import ZepDevError
from zep_dev.infrastructure import container_engine
from zep_dev.infrastructure.execution import CommandResult


def test_image_selection_excludes_cluster_and_digest_references() -> None:
    refs = images.parse_image_refs(
        "REF TYPE\n"
        "ghcr.io/example/app:1.2 image\n"
        "ghcr.io/example/app@sha256:abc image\n"
        "registry.k8s.io/pause:3.10 image\n"
    )
    assert images.select_image_refs(refs, ()) == ["ghcr.io/example/app:1.2"]


def test_list_images_uses_selected_cluster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_execute: FakeExecuteFactory
) -> None:
    first = ExecutionTarget("first", tmp_path)
    second = ExecutionTarget("second", tmp_path)
    monkeypatch.setattr(images, "choose_engine", lambda: "podman")
    calls: list[tuple[ExecutionTarget, tuple[str, ...]]] = []

    def list_nodes(
        target: ExecutionTarget, *args: str, **_kwargs: object
    ) -> CommandResult:
        calls.append((target, args))
        return CommandResult(0, "worker\n", "")

    monkeypatch.setattr(images, "kind", list_nodes)
    fake_execute(images).on(
        "podman", "exec", "worker", stdout="ghcr.io/example/app:1.2 image\n"
    )
    assert images.list_images(first) == ["ghcr.io/example/app:1.2"]
    assert images.list_images(second) == ["ghcr.io/example/app:1.2"]
    assert calls == [
        (first, ("get", "nodes", "--name", first.cluster_name)),
        (second, ("get", "nodes", "--name", second.cluster_name)),
    ]


@pytest.mark.parametrize(
    ("engine", "options"),
    [
        ("podman", ("--multi-image-archive", "--format", "docker-archive")),
        ("docker", ()),
    ],
)
def test_dump_pulls_missing_and_saves(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_execute: FakeExecuteFactory,
    engine: str,
    options: tuple[str, ...],
) -> None:
    target = ExecutionTarget("first", tmp_path)
    monkeypatch.setattr(images, "choose_engine", lambda: engine)
    monkeypatch.setattr(
        images, "list_images", lambda *_args, **_kwargs: ["example/app:1"]
    )
    fake = (
        fake_execute(container_engine)
        .on(engine, "image", "inspect", returncode=1)
        .on(engine, "pull")
        .on(engine, "save")
    )
    output = tmp_path / "archives" / "images.tar"
    images.dump_images(target, output)
    assert output.parent.is_dir()
    [pull] = fake.calls_for(engine, "pull")
    [save] = fake.calls_for(engine, "save")
    assert pull.args == (engine, "pull", "example/app:1")
    assert fake.calls.index(pull) < fake.calls.index(save)
    assert save.args == (
        engine,
        "save",
        *options,
        "-o",
        str(output),
        "example/app:1",
    )


def test_load_validates_archive_and_uses_selected_cluster(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = ExecutionTarget("first", tmp_path)
    called: list[tuple[str, ...]] = []

    def load(target: ExecutionTarget, *args: str) -> CommandResult:
        called.append((target.name, *args))
        return CommandResult(0, "", "")

    monkeypatch.setattr(kind, "kind", load)
    with pytest.raises(ZepDevError, match="missing or empty"):
        images.load_images(target, tmp_path / "missing.tar")
    archive = tmp_path / "images.tar"
    archive.write_bytes(b"archive")
    images.load_images(target, archive)
    assert called == [
        ("first", "load", "image-archive", str(archive), "--name", "zep-dev-first")
    ]


@pytest.mark.parametrize(
    ("ref", "normalized"),
    [
        ("busybox", "docker.io/library/busybox:latest"),
        ("busybox:1.36", "docker.io/library/busybox:1.36"),
        ("bitnami/redis:7", "docker.io/bitnami/redis:7"),
        ("ghcr.io/zepben/eas:1.0.0", "ghcr.io/zepben/eas:1.0.0"),
        ("localhost/app", "localhost/app:latest"),
        ("registry:5000/app:1", "registry:5000/app:1"),
        ("ghcr.io/zepben/eas@sha256:abc", "ghcr.io/zepben/eas@sha256:abc"),
    ],
)
def test_image_reference_is_normalized_as_containerd_records_it(
    ref: str, normalized: str
) -> None:
    assert images.normalize_image_ref(ref) == normalized


@pytest.fixture
def preload_cluster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> list[tuple[ExecutionTarget, tuple[str, ...]]]:
    """A cluster with a control plane and a worker that hold different images."""
    kind_calls: list[tuple[ExecutionTarget, tuple[str, ...]]] = []

    def list_nodes(
        target: ExecutionTarget, *args: str, **_kwargs: object
    ) -> CommandResult:
        kind_calls.append((target, args))
        return CommandResult(
            0,
            f"{target.cluster_name}-control-plane\n"
            f"{target.cluster_name}-worker\n"
            f"{target.cluster_name}-external-load-balancer\n",
            "",
        )

    monkeypatch.setattr(images, "kind", list_nodes)
    monkeypatch.setattr(
        images,
        "load_image_archive",
        lambda target, archive: kind_calls.append((target, ("load", str(archive)))),
    )
    return kind_calls


def node_images(target: ExecutionTarget, fake: FakeExecute, engine: str) -> FakeExecute:
    return fake.on(
        engine,
        "exec",
        f"{target.cluster_name}-control-plane",
        stdout="docker.io/library/busybox:1.36 image\nghcr.io/zepben/eas:1.0.0 image\n",
    ).on(
        engine,
        "exec",
        f"{target.cluster_name}-worker",
        stdout="docker.io/library/busybox:1.36 image\n",
    )


@pytest.mark.parametrize("engine", ["podman", "docker"])
def test_preload_loads_images_any_node_lacks_pulled_with_registry_configuration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_execute: FakeExecuteFactory,
    preload_cluster: list[tuple[ExecutionTarget, tuple[str, ...]]],
    engine: str,
) -> None:
    target = ExecutionTarget("first", tmp_path)
    target.directory.mkdir(parents=True)
    registry_config = tmp_path / "auth.json"
    registry_config.write_text('{"auths": {}}', encoding="utf-8")
    monkeypatch.setattr(images, "choose_engine", lambda: engine)
    monkeypatch.setattr(
        images,
        "application_images",
        lambda *_args: {
            "busybox:1.36",  # On every node.
            "ghcr.io/zepben/eas:1.0.0",  # On the control plane only.
            "ghcr.io/zepben/migrate:2",  # On no node.
            "ghcr.io/zepben/pinned@sha256:abc",  # Left to the kubelet.
        },
    )
    configs: list[Path] = []

    def read_config(args: tuple[str, ...], _kwargs: dict[str, object]) -> None:
        if engine == "podman":
            configs.append(Path(option_value(args, "--authfile")))
        else:
            configs.append(
                (Path(option_value(args, "--config")) / "config.json").resolve()
            )

    archives: list[Path] = []
    fake = node_images(target, fake_execute(images), engine)
    if engine == "podman":
        fake.on(engine, "pull", hook=read_config)
    else:
        fake.on(engine, "--config", hook=read_config)
    fake_execute(container_engine).on(
        engine, "save", hook=lambda args, _kwargs: archives.append(Path(args[-3]))
    )
    images.preload_application_images(target, [], {}, registry_config)
    pulled = [call.args[-1] for call in fake.calls if "pull" in call.args]
    assert pulled == ["ghcr.io/zepben/eas:1.0.0", "ghcr.io/zepben/migrate:2"]
    assert configs == [registry_config, registry_config]
    [archive] = archives
    assert archive.parent.parent == target.directory
    assert preload_cluster[-1] == (target, ("load", str(archive)))
    assert not any(
        call.args[2].endswith("external-load-balancer")
        for call in fake.calls_for(engine, "exec")
    )


def test_preload_changes_nothing_when_every_node_has_the_images(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_execute: FakeExecuteFactory,
    preload_cluster: list[tuple[ExecutionTarget, tuple[str, ...]]],
) -> None:
    target = ExecutionTarget("first", tmp_path)
    monkeypatch.setattr(images, "choose_engine", lambda: "podman")
    monkeypatch.setattr(images, "application_images", lambda *_args: {"busybox:1.36"})
    fake = node_images(target, fake_execute(images), "podman")
    images.preload_application_images(target, [], {}, tmp_path / "auth.json")
    assert fake.calls_for("podman", "pull") == []
    assert all(args[0] != "load" for _target, args in preload_cluster)
