from pathlib import Path

import pytest

from tests.support.execution import FakeExecuteFactory, option_value
from zep_dev.infrastructure import container_engine


def test_digest_pinned_references_are_split_from_tagged_ones() -> None:
    tagged, pinned = container_engine.split_digest_refs(
        ["b/app:1", "a/app:2", "a/app@sha256:abc", "a/app@sha512:def", "b/app:1"]
    )
    assert tagged == ["a/app:2", "b/app:1"]
    assert pinned == ["a/app@sha256:abc", "a/app@sha512:def"]


def test_pull_without_auth_file_uses_engine_default_credentials(
    fake_execute: FakeExecuteFactory,
) -> None:
    fake = fake_execute(container_engine).on("podman", "pull")
    container_engine.pull_image("podman", "example/app:1")
    [pull] = fake.calls
    assert pull.args == ("podman", "pull", "example/app:1")


def test_podman_pull_authenticates_with_the_given_auth_file(
    tmp_path: Path, fake_execute: FakeExecuteFactory
) -> None:
    auth_file = tmp_path / "auth.json"
    fake = fake_execute(container_engine).on("podman", "pull")
    container_engine.pull_image("podman", "example/app:1", auth_file)
    [pull] = fake.calls
    assert option_value(pull.args, "--authfile") == str(auth_file)
    assert pull.args[-1] == "example/app:1"


def test_docker_pull_reads_the_given_auth_file_as_its_config(
    tmp_path: Path, fake_execute: FakeExecuteFactory
) -> None:
    auth_file = tmp_path / "auth.json"
    auth_file.write_text('{"auths": {}}', encoding="utf-8")
    configs: list[Path] = []

    def read_config(args: tuple[str, ...], _kwargs: dict[str, object]) -> None:
        config = Path(option_value(args, "--config")) / "config.json"
        configs.append(config.resolve())

    fake = fake_execute(container_engine).on("docker", "--config", hook=read_config)
    container_engine.pull_image("docker", "example/app:1", auth_file)
    [pull] = fake.calls
    assert pull.args[-2:] == ("pull", "example/app:1")
    assert configs == [auth_file.resolve()]


@pytest.mark.parametrize(("present", "pulled"), [(0, []), (1, ["example/app:1"])])
def test_pull_missing_pulls_only_images_absent_from_the_host(
    fake_execute: FakeExecuteFactory, present: int, pulled: list[str]
) -> None:
    fake = (
        fake_execute(container_engine)
        .on("podman", "image", "inspect", returncode=present)
        .on("podman", "pull")
    )
    container_engine.pull_missing_images("podman", ["example/app:1"])
    assert [call.args[-1] for call in fake.calls_for("podman", "pull")] == pulled
