"""Helm commands and parallel application installs for one Environment."""

import os
import signal
import subprocess
import sys
from collections.abc import Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import assert_never

import yaml
from pydantic import BaseModel, ConfigDict, TypeAdapter

from zep_dev.development_environments.chart_sources import (
    ChartRef,
    SourceChartRef,
    VersionChartRef,
)
from zep_dev.development_environments.distributions import APP_HELM_TIMEOUT
from zep_dev.development_environments.local_charts import LocalChartRef
from zep_dev.development_environments.services import HelmService
from zep_dev.development_environments.target import (
    ExecutionTarget,
    kubernetes_environment,
)
from zep_dev.infrastructure.execution import CommandResult, execute
from zep_dev.infrastructure.tool_installation import resolve

_HELM_TERMINATION_GRACE_SECONDS = 2.0


class _Release(BaseModel):
    model_config = ConfigDict(strict=True)
    namespace: str
    name: str
    status: str


_RELEASES: TypeAdapter[list[_Release]] = TypeAdapter(list[_Release])


def helm(
    target: ExecutionTarget,
    *args: str,
    capture_stdout: bool = False,
    capture_stderr: bool = False,
    check: bool = True,
    timeout: float | None = None,
) -> CommandResult:
    return execute(
        "helm",
        *args,
        "--kubeconfig",
        str(target.kubeconfig),
        "--kube-context",
        target.context,
        capture_stdout=capture_stdout,
        capture_stderr=capture_stderr,
        check=check,
        timeout=timeout,
        env=kubernetes_environment(target),
    )


def release_statuses(target: ExecutionTarget) -> dict[tuple[str, str], str]:
    result = helm(
        target,
        "list",
        "--all-namespaces",
        "--output=json",
        capture_stdout=True,
    )
    releases = _RELEASES.validate_json(result.stdout)
    return {(item.namespace, item.name): item.status for item in releases}


def _write_values(
    directory: Path, filename: str, values: Mapping[str, object]
) -> Path | None:
    """Write a non-empty values layer and return its path, or None when empty."""
    if not values:
        return None
    path = directory / filename
    path.write_text(
        yaml.safe_dump(dict(values), default_flow_style=False), encoding="utf-8"
    )
    return path


def _service_chart_args(
    target: ExecutionTarget, name: str, service: HelmService
) -> list[str]:
    """The release and chart a supporting service is installed with."""
    args = [
        name,
        service.chart,
        "--namespace",
        target.namespace_for(service.namespace),
        "--version",
        service.version,
    ]
    if service.repository is not None:
        args.extend(["--repo", service.repository])
    return args


def install_service(
    target: ExecutionTarget,
    name: str,
    service: HelmService,
    overlay: Mapping[str, object],
) -> None:
    args = [
        "install",
        *_service_chart_args(target, name, service),
        "--create-namespace",
        "--wait",
    ]
    with TemporaryDirectory(prefix="zep-dev-service-") as temporary_directory:
        directory = Path(temporary_directory)
        values_path = _write_values(directory, "values.yaml", service.values)
        overlay_path = _write_values(directory, "local-repos-overlay.yaml", overlay)
        for path in (values_path, overlay_path):
            if path is not None:
                args.extend(["-f", str(path)])
        helm(target, *args)


def render_service(target: ExecutionTarget, name: str, service: HelmService) -> str:
    """Render a supporting service as it would be installed, without a cluster.

    The Argo repository overlay is left out: it needs Bindings and names no images.
    """
    with TemporaryDirectory(prefix="zep-dev-render-") as temporary_directory:
        directory = Path(temporary_directory)
        args = _service_chart_args(target, name, service)
        values_path = _write_values(directory, "values.yaml", service.values)
        if values_path is not None:
            args.extend(["-f", str(values_path)])
        return _render(args, directory)


def _application_chart_args(
    target: ExecutionTarget, ref: ChartRef, values_path: Path | None
) -> list[str]:
    """The release, chart and values an Application is installed with."""
    args = [ref.name, ref.chart, "--namespace", target.namespace]
    match ref:
        case LocalChartRef():
            pass  # The package file fixes the version.
        case VersionChartRef() | SourceChartRef():
            args.extend(["--version", ref.version])
        case _:
            assert_never(ref)
    if values_path is not None:
        args.extend(["-f", str(values_path)])
    return args


def application_install_args(
    target: ExecutionTarget,
    ref: ChartRef,
    values_path: Path | None = None,
) -> list[str]:
    return [
        "helm",
        "upgrade",
        "--install",
        *_application_chart_args(target, ref, values_path),
        "--kubeconfig",
        str(target.kubeconfig),
        "--kube-context",
        target.context,
        "--wait",
        f"--timeout={APP_HELM_TIMEOUT}",
        # The chart is the source of truth on every create. Without this, a field another manager changed since the
        # last install (e.g. a test scaling a Deployment through its scale subresource) fails the upgrade.
        "--server-side=true",
        "--force-conflicts",
    ]


def render_application(
    target: ExecutionTarget, ref: ChartRef, values: Mapping[str, object]
) -> str:
    """Render an Application as it would be installed, without a cluster."""
    with TemporaryDirectory(prefix="zep-dev-render-") as temporary_directory:
        directory = Path(temporary_directory)
        values_path = _write_values(directory, f"{ref.name}-values.yaml", values)
        return _render(_application_chart_args(target, ref, values_path), directory)


def _render(chart_args: Sequence[str], directory: Path) -> str:
    """Read the manifests from the files Helm writes under `directory/manifests`.

    The values files share `directory` but are never read back. Stdout is not read.

    Helm prints notices to stdout, such as `Pulled:` for an OCI chart, and their
    wording changes between Helm versions. Rendering is client-side only; it needs
    no cluster, so no target is passed.
    """
    execute(
        "helm",
        "template",
        *chart_args,
        "--no-hooks",
        "--output-dir",
        str(directory / "manifests"),
        # Keeps Helm's notices off zep-dev's stdout, which some commands keep
        # machine-readable.
        capture_stdout=True,
    )
    # Every file starts with `---`, so joined they are one multi-document stream.
    return "".join(
        path.read_text(encoding="utf-8")
        for path in sorted((directory / "manifests").rglob("*"))
        if path.is_file()
    )


def stop_helm_processes(processes: Sequence[subprocess.Popen[str]]) -> None:
    """Terminate all siblings before waiting, with one shared grace period."""
    try:
        for process in processes:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
        deadline = monotonic() + _HELM_TERMINATION_GRACE_SECONDS
        for process in processes:
            with suppress(subprocess.TimeoutExpired):
                process.communicate(timeout=max(0.0, deadline - monotonic()))
    finally:
        for process in processes:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
        for process in processes:
            process.communicate()


def install_applications(
    target: ExecutionTarget,
    refs: Sequence[ChartRef],
    values: Mapping[str, Mapping[str, object]],
) -> None:
    if not refs:
        return
    resolve("helm")
    with TemporaryDirectory(prefix="zep-dev-apps-") as directory:
        temporary = Path(directory)
        processes: set[subprocess.Popen[str]] = set()
        try:
            for ref in refs:
                values_path = _write_values(
                    temporary, f"{ref.name}-values.yaml", values.get(ref.name, {})
                )
                process = subprocess.Popen(
                    application_install_args(target, ref, values_path),
                    env=kubernetes_environment(target),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    encoding="utf-8",
                    errors="replace",
                    start_new_session=True,
                )
                processes.add(process)
            while processes:
                for process in tuple(processes):
                    try:
                        stdout, stderr = process.communicate(timeout=0.1)
                    except subprocess.TimeoutExpired:
                        continue
                    if process.returncode:
                        print(stdout, end="", flush=True)
                        print(stderr, file=sys.stderr, end="", flush=True)
                        raise subprocess.CalledProcessError(
                            process.returncode,
                            process.args,
                            output=stdout,
                            stderr=stderr,
                        )
                    processes.remove(process)
        finally:
            stop_helm_processes(list(processes))
