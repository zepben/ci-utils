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
from zep_dev.infrastructure.tools import resolve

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


def _write_values_files(
    directory: Path, layers: Mapping[str, Mapping[str, object]]
) -> list[Path]:
    """Write each non-empty values layer to `<name>.yaml`, in order."""
    paths = []
    for name, values in layers.items():
        if values:
            path = directory / f"{name}.yaml"
            path.write_text(
                yaml.safe_dump(dict(values), default_flow_style=False), encoding="utf-8"
            )
            paths.append(path)
    return paths


def _service_chart_args(
    target: ExecutionTarget,
    name: str,
    service: HelmService,
    values_paths: Sequence[Path],
) -> list[str]:
    """The release, chart and values a supporting service is installed with."""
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
    for path in values_paths:
        args.extend(["-f", str(path)])
    return args


def install_service(
    target: ExecutionTarget,
    name: str,
    service: HelmService,
    overlay: Mapping[str, object],
) -> None:
    with TemporaryDirectory(prefix="zep-dev-service-") as directory:
        paths = _write_values_files(
            Path(directory),
            {"values": service.values, "local-repos-overlay": overlay},
        )
        helm(
            target,
            "install",
            *_service_chart_args(target, name, service, paths),
            "--create-namespace",
            "--wait",
        )


def render_service(target: ExecutionTarget, name: str, service: HelmService) -> str:
    """Render a supporting service as it would be installed, without a cluster.

    The Argo repository overlay is left out: it needs Bindings and names no images.
    """
    with TemporaryDirectory(prefix="zep-dev-render-") as directory:
        paths = _write_values_files(Path(directory), {"values": service.values})
        return _render(_service_chart_args(target, name, service, paths))


def _application_chart_args(
    target: ExecutionTarget, ref: ChartRef, values_paths: Sequence[Path]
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
    for path in values_paths:
        args.extend(["-f", str(path)])
    return args


def _application_install_args(
    target: ExecutionTarget, ref: ChartRef, values_paths: Sequence[Path]
) -> list[str]:
    return [
        "helm",
        "upgrade",
        "--install",
        *_application_chart_args(target, ref, values_paths),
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
    with TemporaryDirectory(prefix="zep-dev-render-") as directory:
        paths = _write_values_files(Path(directory), {f"{ref.name}-values": values})
        return _render(_application_chart_args(target, ref, paths))


def _render(chart_args: Sequence[str]) -> str:
    # Rendering is client-side only; it needs no cluster, so no target is passed.
    return execute(
        "helm", "template", *chart_args, "--skip-tests", capture_stdout=True
    ).stdout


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
                paths = _write_values_files(
                    temporary, {f"{ref.name}-values": values.get(ref.name, {})}
                )
                process = subprocess.Popen(
                    _application_install_args(target, ref, paths),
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
