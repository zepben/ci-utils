import subprocess
import sys
import time
from pathlib import Path

import pytest

from zep_dev.errors import ZepDevError
from zep_dev.infrastructure import execution, tools


def test_execute_forwards_input_environment_and_captured_streams() -> None:
    result = execution.execute(
        sys.executable,
        "-c",
        "import os, sys; print(os.environ['ZEP_TEST']); print(sys.stdin.read()); print('diagnostic', file=sys.stderr)",
        input="payload",
        env={"ZEP_TEST": "selected"},
        capture_stdout=True,
        capture_stderr=True,
        skip_resolve=True,
        timeout=10,
    )
    assert result == execution.CommandResult(0, "selected\npayload\n", "diagnostic\n")


def test_execute_sends_uncaptured_child_stdout_to_stderr(
    capfd: pytest.CaptureFixture[str],
) -> None:
    result = execution.execute(
        sys.executable,
        "-c",
        "print('STEP 1/2: FROM scratch')",
        skip_resolve=True,
        timeout=10,
    )
    captured = capfd.readouterr()
    assert captured.out == ""
    assert captured.err == "STEP 1/2: FROM scratch\n"
    assert result.stdout == ""


@pytest.mark.parametrize("check", [False, True], ids=["return-result", "raise-failure"])
def test_execute_preserves_failure_code_and_streams(check: bool) -> None:
    args = (
        sys.executable,
        "-c",
        "import sys; print('output'); print('error', file=sys.stderr); sys.exit(3)",
    )
    if check:
        with pytest.raises(subprocess.CalledProcessError) as failure:
            execution.execute(
                *args, capture_stdout=True, capture_stderr=True, skip_resolve=True
            )
        assert failure.value.returncode == 3
        assert failure.value.cmd == list(args)
        assert failure.value.stdout == "output\n"
        assert failure.value.stderr == "error\n"
    else:
        assert execution.execute(
            *args,
            capture_stdout=True,
            capture_stderr=True,
            skip_resolve=True,
            check=False,
        ) == execution.CommandResult(3, "output\n", "error\n")


def test_execute_checks_managed_tool_availability_before_starting_a_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tools, "get_bin_dir", lambda: tmp_path / "missing-bin")

    def unexpected_process(*args: object, **kwargs: object) -> None:
        pytest.fail("a missing managed tool must be refused before process creation")

    monkeypatch.setattr(subprocess, "run", unexpected_process)
    with pytest.raises(ZepDevError, match="kind not installed"):
        execution.execute("kind", "get", "clusters")


def test_stream_yields_each_line_as_written_and_closing_it_stops_the_command() -> None:
    lines = execution.stream(
        sys.executable,
        "-c",
        "import time; print('first', flush=True); time.sleep(60)",
        skip_resolve=True,
    )
    assert next(lines) == "first"

    started = time.monotonic()
    lines.close()
    assert time.monotonic() - started < 10


def test_stream_raises_the_failure_code_after_the_last_line() -> None:
    args = (sys.executable, "-c", "import sys; print('output'); sys.exit(3)")
    lines = execution.stream(*args, skip_resolve=True)

    assert next(lines) == "output"
    with pytest.raises(subprocess.CalledProcessError) as failure:
        next(lines)
    assert failure.value.returncode == 3
    assert failure.value.cmd == list(args)
