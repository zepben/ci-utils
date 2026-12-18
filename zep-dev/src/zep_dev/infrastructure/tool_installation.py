"""Download, verify and install pinned binary tools."""

import hashlib
import logging
import os
import shutil
import tarfile
import zipfile
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory, mkstemp
from typing import assert_never

import requests
from requests.exceptions import (
    RequestException,
)
from tenacity import (
    Retrying,
    before_sleep_log,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from zep_dev.errors import ZepDevError
from zep_dev.infrastructure.tools import (
    TOOLS_BY_NAME,
    ArchiveFormat,
    RequiredTool,
    get_bin_dir,
    get_record_dir,
)

LOG = logging.getLogger(__name__)

DOWNLOAD_TIMEOUT_SECONDS = 60
DOWNLOAD_ATTEMPTS = 5

type Progress = Callable[
    [str, int | None], AbstractContextManager[Callable[[int], object]]
]
"""Given a label and the length in bytes, if known: a context yielding a function called with each chunk's size."""


def no_progress(
    label: str, length: int | None
) -> AbstractContextManager[Callable[[int], object]]:
    return nullcontext(lambda _bytes: None)


def download_url(
    url: str,
    dest: Path,
    *,
    expected_sha256: str,
    label: str | None = None,
    progress: Progress = no_progress,
) -> None:
    hasher = hashlib.sha256()
    with requests.get(url, stream=True, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:
        response.raise_for_status()
        length = int(response.headers.get("Content-Length", 0)) or None
        with (
            open(dest, "wb") as out,
            progress(label or dest.name, length) as update,
        ):
            for chunk in response.iter_content(chunk_size=8192):
                if not chunk:
                    continue
                out.write(chunk)
                hasher.update(chunk)
                update(len(chunk))
    actual = hasher.hexdigest()
    if actual != expected_sha256:
        dest.unlink(missing_ok=True)
        raise ZepDevError(
            f"SHA256 mismatch for {label or dest.name}: "
            f"expected {expected_sha256}, got {actual}"
        )


def download(
    url: str,
    dest: Path,
    *,
    expected_sha256: str,
    label: str | None = None,
    progress: Progress = no_progress,
) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    for attempt in Retrying(
        stop=stop_after_attempt(DOWNLOAD_ATTEMPTS),
        wait=wait_exponential_jitter(initial=1, max=30),
        retry=retry_if_exception_type(RequestException),
        before_sleep=before_sleep_log(LOG, logging.WARNING),
        reraise=True,
    ):
        with attempt:
            try:
                download_url(
                    url,
                    dest,
                    expected_sha256=expected_sha256,
                    label=label,
                    progress=progress,
                )
            except Exception:
                dest.unlink(missing_ok=True)
                raise


def extract_archive_member(
    archive: Path,
    member: str,
    dest: Path,
    archive_format: ArchiveFormat,
) -> None:
    match archive_format:
        case ArchiveFormat.ZIP:
            with zipfile.ZipFile(archive) as zipped:
                try:
                    zip_source = zipped.open(member)
                except KeyError as exc:
                    raise Exception(f"Archive member not found: {member}") from exc
                with zip_source, dest.open("wb") as output:
                    shutil.copyfileobj(zip_source, output)
        case ArchiveFormat.TAR_GZ:
            with tarfile.open(archive, "r:gz") as tar:
                try:
                    tar_source = tar.extractfile(member)
                except KeyError as exc:
                    raise Exception(f"Archive member not found: {member}") from exc
                if tar_source is None:
                    raise Exception(f"Archive member is not a file: {member}")
                with tar_source, dest.open("wb") as output:
                    shutil.copyfileobj(tar_source, output)
        case ArchiveFormat.NONE:
            raise ValueError("Cannot extract a member from an unarchived tool")
        case _:
            assert_never(archive_format)


def install_binary_tool(
    tool: RequiredTool, tools_dir: Path, progress: Progress = no_progress
) -> Path:
    url = tool.url.format(version=tool.version)
    dest = tools_dir / tool.name
    # Stage in the same directory and rename over the binary: writing into a running
    # binary fails with "Text file busy", an interrupted write would leave a partial
    # binary on PATH, and os.replace cannot rename across filesystems.
    fd, name = mkstemp(dir=tools_dir, prefix=f".{tool.name}.")
    os.close(fd)
    staged = Path(name)
    try:
        if tool.archive_member is None:
            download(
                url,
                staged,
                expected_sha256=tool.sha256,
                label=tool.name,
                progress=progress,
            )
        else:
            member = tool.archive_member.format(version=tool.version)
            with TemporaryDirectory() as tmp:
                work = Path(tmp)
                archive = work / "archive"
                download(
                    url,
                    archive,
                    expected_sha256=tool.sha256,
                    label=tool.name,
                    progress=progress,
                )
                extract_archive_member(archive, member, staged, tool.archive_format)
        staged.chmod(0o755)
        os.replace(staged, dest)
    finally:
        staged.unlink(missing_ok=True)
    LOG.info("Installed %s %s -> %s", tool.name, tool.version, dest)
    return dest


def is_installed(tool: RequiredTool, bin_dir: Path, record_dir: Path) -> bool:
    """The executable is present and its record covers every field of this definition."""
    path = bin_dir / tool.name
    return (
        path.is_file()
        and os.access(path, os.X_OK)
        and tool.is_recorded(record_dir=record_dir)
    )


def install_tools(
    tools: Iterable[RequiredTool],
    bin_dir: Path,
    record_dir: Path,
    progress: Progress = no_progress,
) -> None:
    """Install each tool that `is_installed` does not find."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    record_dir.mkdir(parents=True, exist_ok=True)
    for tool in tools:
        if is_installed(tool, bin_dir, record_dir):
            LOG.info(f"Skipping already installed tool: {tool.name}")
        else:
            # Without a record the tool counts as not installed, so an install interrupted
            # after the replace cannot pass off the new binary as the old one.
            (record_dir / tool.name).unlink(missing_ok=True)
            install_binary_tool(tool, bin_dir, progress)
            tool.write_record(record_dir=record_dir)


def resolve(name: str) -> None:
    """
    Install the pinned tool if it is missing or not the version this zep-dev pins.
    We inject the bin dir in PATH earlier in execution, but
    this acts as a runtime safeguard and prevents accidentally
    adding another tool that is not covered.
    """
    tool = TOOLS_BY_NAME.get(name)
    if tool is None:
        raise Exception(f"Failed to locate tool: {name}")
    bin_dir, record_dir = get_bin_dir(), get_record_dir()
    if not is_installed(tool, bin_dir, record_dir):
        LOG.warning(
            "Installing %s %s, which this command needs", tool.name, tool.version
        )
        install_tools([tool], bin_dir, record_dir)
