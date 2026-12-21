"""Execute commands, installing and validating the managed tools they run, with explicit process inputs."""

import logging
import subprocess
from collections.abc import Generator, Mapping
from dataclasses import dataclass

from zep_dev.infrastructure.tool_installation import resolve

LOG = logging.getLogger(__name__)

STDERR_FD = 2


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str


def execute(
    *args: str,
    capture_stdout: bool = False,
    capture_stderr: bool = False,
    skip_resolve: bool = False,
    check: bool = True,
    input: str | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float | None = None,
) -> CommandResult:
    if not skip_resolve:
        resolve(args[0])
    LOG.debug("Executing: %s", list(args))
    completed = subprocess.run(
        list(args),
        input=input,
        text=True,
        # zep-dev's stdout carries only data its own code prints; a child's output
        # is data only when captured, so uncaptured output is diagnostics.
        # A descriptor, not sys.stderr, which may have no fileno() under capture.
        stdout=subprocess.PIPE if capture_stdout else STDERR_FD,
        stderr=subprocess.PIPE if capture_stderr else None,
        check=False,
        env=env,
        timeout=timeout,
    )
    result = CommandResult(
        returncode=completed.returncode,
        stdout=completed.stdout or "",
        stderr=completed.stderr or "",
    )
    if check and result.returncode != 0:
        raise subprocess.CalledProcessError(
            result.returncode,
            list(args),
            output=result.stdout,
            stderr=result.stderr,
        )
    return result


def stream(*args: str, skip_resolve: bool = False) -> Generator[str, None, None]:
    """Yield the command's stdout line by line as it writes it; its stderr is zep-dev's.

    Closing the iterator early stops the command. A failure code raises once its
    last line is read.
    """
    if not skip_resolve:
        resolve(args[0])
    LOG.debug("Streaming: %s", list(args))
    with subprocess.Popen(list(args), stdout=subprocess.PIPE, text=True) as process:
        assert process.stdout is not None
        try:
            for line in process.stdout:
                yield line.removesuffix("\n")
        except BaseException:
            process.terminate()
            raise
    if process.returncode != 0:
        raise subprocess.CalledProcessError(process.returncode, list(args))
