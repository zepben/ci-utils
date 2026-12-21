import os
from pathlib import Path, PurePosixPath

import pytest

from zep_dev.agent_sandboxes.mounts import select_mounts
from zep_dev.agent_sandboxes.spec import (
    Mount,
    SandboxHostPaths,
    SandboxPath,
    sandbox_host_paths,
    sandbox_name,
)
from zep_dev.errors import ZepDevError


@pytest.fixture
def paths() -> SandboxHostPaths:
    return sandbox_host_paths(os.environ, sandbox_name("hcs"))


def select(paths: SandboxHostPaths, *ad_hoc: str) -> tuple[Mount, ...]:
    return select_mounts(paths, os.environ, ad_hoc, Path.cwd())


def at(path: str) -> SandboxPath:
    return SandboxPath(PurePosixPath(path))


def test_without_sandboxes_yaml_there_are_no_standard_mounts(
    paths: SandboxHostPaths,
) -> None:
    assert select(paths) == ()


def test_an_empty_sandboxes_yaml_has_no_mounts(
    paths: SandboxHostPaths, sandboxes_config: Path
) -> None:
    sandboxes_config.write_text("")
    assert select(paths) == ()


def test_ad_hoc_mounts_are_added_to_the_standard_mounts(
    paths: SandboxHostPaths, sandboxes_config: Path, isolated_home: Path
) -> None:
    for name in ("scripts", "notes"):
        (isolated_home / name).mkdir()
    sandboxes_config.write_text("mounts: [~/scripts]\n")

    assert set(select(paths, "~/notes")) == {
        Mount(isolated_home / "scripts", at("/home/dev/scripts")),
        Mount(isolated_home / "notes", at("/home/dev/notes")),
    }


def test_sandboxes_yaml_is_read_from_the_developers_config_directory_alone(
    paths: SandboxHostPaths,
    isolated_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An Agent can write to Binds and Clones, so a file there must not add Mounts."""
    (isolated_home / "x").mkdir()
    work = tmp_path / "work"
    for path in (work / ".zep-dev/sandboxes.yaml", work / "sandboxes.yaml"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("mounts: [~/x]\n")
    monkeypatch.chdir(work)

    assert select(paths) == ()


def test_a_symlinked_host_path_is_mounted_with_its_symlinks_followed(
    paths: SandboxHostPaths, isolated_home: Path
) -> None:
    """Podman relabels only the link, so the Sandbox could not read its target (H1)."""
    real = isolated_home / "dotfiles/.bashrc"
    real.parent.mkdir()
    real.touch()
    (isolated_home / "bashrc").symlink_to(real)

    assert select(paths, "~/bashrc:~/.bashrc.d/w.sh") == (
        Mount(real, at("/home/dev/.bashrc.d/w.sh")),
    )


def test_a_missing_host_path_is_refused(paths: SandboxHostPaths) -> None:
    with pytest.raises(ZepDevError, match="No such file or directory"):
        select(paths, "~/missing")


@pytest.mark.parametrize("source", ["zep-dev/sandboxes", "."])
def test_a_mount_must_not_overlap_zep_dev_state(
    paths: SandboxHostPaths, source: str
) -> None:
    state = paths.zep_dev_state
    (state / "sandboxes").mkdir(parents=True)
    with pytest.raises(ZepDevError, match="overlaps"):
        select(paths, f"{(state.parent / source).resolve()}:~/x")


def test_a_symlink_into_zep_dev_state_is_refused(
    paths: SandboxHostPaths, isolated_home: Path
) -> None:
    paths.zep_dev_state.mkdir(parents=True)
    (isolated_home / "innocent").symlink_to(paths.zep_dev_state)
    with pytest.raises(ZepDevError, match="overlaps"):
        select(paths, "~/innocent")


def test_a_relative_path_in_sandboxes_yaml_is_refused_naming_the_file(
    paths: SandboxHostPaths, sandboxes_config: Path
) -> None:
    sandboxes_config.write_text("mounts: [notes]\n")
    with pytest.raises(ZepDevError, match=f"in {sandboxes_config}: .*absolute"):
        select(paths)


@pytest.mark.parametrize(
    "text", ["mounts: [~/a]\nextra: 1\n", "mounts: ~/a\n", "mounts: [\n", "- ~/a\n"]
)
def test_an_invalid_sandboxes_yaml_is_refused_naming_it(
    paths: SandboxHostPaths, sandboxes_config: Path, text: str
) -> None:
    sandboxes_config.write_text(text)
    with pytest.raises(ZepDevError, match=f"Cannot read {sandboxes_config}"):
        select(paths)


def test_standard_and_ad_hoc_mounts_must_not_overlap(
    paths: SandboxHostPaths, sandboxes_config: Path, isolated_home: Path
) -> None:
    for name in ("scripts", "a"):
        (isolated_home / name).mkdir()
    sandboxes_config.write_text("mounts: [~/scripts]\n")
    with pytest.raises(ValueError, match="overlap"):
        select(paths, "~/a:~/scripts")


def test_an_invalid_ad_hoc_mount_is_refused_naming_it(paths: SandboxHostPaths) -> None:
    with pytest.raises(ZepDevError, match="--mount '~/x:notes'"):
        select(paths, "~/x:notes")
