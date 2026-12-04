"""Choose an available host container engine, and pull, build and save images with it."""

import os
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from subprocess import CalledProcessError
from tempfile import TemporaryDirectory

from zep_dev.errors import ZepDevError
from zep_dev.infrastructure.execution import execute


def choose_engine() -> str:
    provider = os.environ.get("KIND_EXPERIMENTAL_PROVIDER")
    if provider:
        if provider not in {"podman", "docker"}:
            raise ValueError(
                f"Unsupported KIND_EXPERIMENTAL_PROVIDER={provider!r}; "
                "expected podman or docker"
            )
        return provider
    for engine in ("podman", "docker"):
        try:
            execute(
                engine,
                "version",
                capture_stdout=True,
                capture_stderr=True,
                skip_resolve=True,
            )
        except (CalledProcessError, OSError):
            continue
        return engine
    raise ZepDevError("neither podman nor docker is available")


def split_digest_refs(refs: Iterable[str]) -> tuple[list[str], list[str]]:
    """Sorted tagged references, and digest-pinned ones, which an archive cannot name."""
    tagged = sorted({ref for ref in refs if "@" not in ref})
    pinned = sorted({ref for ref in refs if "@" in ref})
    return tagged, pinned


def pull_image(engine: str, ref: str, auth_file: Path | None = None) -> None:
    """Pull ref, authenticating with auth_file when given, else the engine's default."""
    if auth_file is None:
        execute(engine, "pull", ref, skip_resolve=True)
    elif engine == "podman":
        execute(engine, "pull", f"--authfile={auth_file}", ref, skip_resolve=True)
    else:
        # Docker reads only a directory's config.json.
        with TemporaryDirectory(prefix="zep-dev-docker-config-") as directory:
            (Path(directory) / "config.json").symlink_to(auth_file.resolve())
            execute(engine, "--config", directory, "pull", ref, skip_resolve=True)


def pull_missing_images(engine: str, refs: Sequence[str]) -> None:
    for ref in refs:
        result = execute(
            engine,
            "image",
            "inspect",
            ref,
            capture_stdout=True,
            capture_stderr=True,
            skip_resolve=True,
            check=False,
        )
        if result.returncode != 0:
            pull_image(engine, ref)


def build_image(
    engine: str, context: Path, secrets: Mapping[str, Path], iidfile: Path
) -> str:
    """Build the Dockerfile in context and return the image ID."""
    secret_options = [f"--secret=id={name},src={src}" for name, src in secrets.items()]
    execute(
        engine,
        "build",
        *secret_options,
        "--iidfile",
        str(iidfile),
        str(context),
        skip_resolve=True,
    )
    image_id = iidfile.read_text().strip()
    if not image_id:
        raise RuntimeError(f"{engine} build wrote no image ID to {iidfile}")
    return image_id


def tag_image(engine: str, image_id: str, ref: str) -> None:
    execute(engine, "tag", image_id, ref, skip_resolve=True)


def save_image_archive(engine: str, output: Path, refs: Sequence[str]) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    save_options = (
        ["--multi-image-archive", "--format", "docker-archive"]
        if engine == "podman"
        else []
    )
    execute(engine, "save", *save_options, "-o", str(output), *refs, skip_resolve=True)
