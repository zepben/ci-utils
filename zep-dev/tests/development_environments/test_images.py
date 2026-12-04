from pathlib import Path

import pytest

from tests.support.execution import FakeExecuteFactory
from zep_dev.development_environments import images, kind
from zep_dev.development_environments.target import ExecutionTarget
from zep_dev.errors import ZepDevError
from zep_dev.infrastructure import container_engine
from zep_dev.infrastructure.execution import CommandResult


def test_archive_selection_excludes_cluster_and_digest_references() -> None:
    refs = images._parse_ctr_image_refs(
        "REF TYPE\n"
        "ghcr.io/example/app:1.2 image\n"
        "ghcr.io/example/app@sha256:abc image\n"
        "registry.k8s.io/pause:3.10 image\n"
    )
    assert images._select_archive_image_refs(refs, ()) == ["ghcr.io/example/app:1.2"]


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

    monkeypatch.setattr(kind, "kind", list_nodes)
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


@pytest.mark.parametrize(
    ("nodes", "node_options"),
    [
        (
            ["zep-dev-first-worker", "zep-dev-first-worker2"],
            ("--nodes", "zep-dev-first-worker,zep-dev-first-worker2"),
        ),
        (["zep-dev-first-control-plane"], ("--nodes", "zep-dev-first-control-plane")),
    ],
    ids=["several-nodes", "one-node"],
)
def test_archives_load_into_selected_nodes(
    tmp_path: Path,
    fake_execute: FakeExecuteFactory,
    nodes: list[str],
    node_options: tuple[str, ...],
) -> None:
    target = ExecutionTarget("first", tmp_path)
    calls = fake_execute(kind).on("kind", "load", "image-archive")
    archives = [tmp_path / "app.tar", tmp_path / "worker.tar"]
    for archive in archives:
        archive.write_bytes(b"archive")

    images.load_images(target, archives, nodes)

    assert [call.args for call in calls.calls] == [
        ("kind", "load", "image-archive", str(archive), "--name", "zep-dev-first")
        + node_options
        for archive in archives
    ]


def test_every_archive_is_checked_before_any_is_loaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = ExecutionTarget("first", tmp_path)
    archive = tmp_path / "images.tar"
    archive.write_bytes(b"archive")
    monkeypatch.setattr(kind, "kind", lambda *_args: pytest.fail("loaded an archive"))

    with pytest.raises(ZepDevError, match="missing or empty"):
        images.load_images(
            target, [archive, tmp_path / "missing.tar"], ["zep-dev-first-worker"]
        )
