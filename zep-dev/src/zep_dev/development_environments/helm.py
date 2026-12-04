"""Helm commands and parallel application installs for one Environment."""

import os
import signal
import subprocess
import sys
from collections.abc import Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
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


def install_service(
    target: ExecutionTarget,
    name: str,
    service: HelmService,
    overlay: Mapping[str, object],
) -> None:
    namespace = target.namespace_for(service.namespace)
    chart = service.chart
    args = [
        "install",
        name,
        chart,
        "--namespace",
        namespace,
        "--create-namespace",
        "--version",
        service.version,
        "--wait",
    ]
    if service.repository is not None:
        args.extend(["--repo", service.repository])
    with TemporaryDirectory(prefix="zep-dev-service-") as temporary_directory:
        for filename, values in (
            ("values.yaml", service.values),
            ("local-repos-overlay.yaml", overlay),
        ):
            if values:
                path = Path(temporary_directory) / filename
                path.write_text(
                    yaml.safe_dump(values, default_flow_style=False), encoding="utf-8"
                )
                args.extend(["-f", str(path)])
        helm(target, *args)


@dataclass(frozen=True)
class ApplicationChart:
    """An Application's chart as one package file, and the values it installs with.

    Rendering for Image preload and the install both read this file, so each chart
    is downloaded once and both see the same chart.
    """

    name: str
    package: Path
    values_file: Path | None = None


def _write_application_values(
    directory: Path, name: str, values: Mapping[str, Mapping[str, object]]
) -> Path | None:
    if not values.get(name):
        return None
    path = directory / f"{name}-values.yaml"
    path.write_text(
        yaml.safe_dump(values[name], default_flow_style=False), encoding="utf-8"
    )
    return path


def _pull_chart(target: ExecutionTarget, ref: ChartRef, directory: Path) -> Path:
    match ref:
        case LocalChartRef():
            return ref.package
        case VersionChartRef() | SourceChartRef():
            destination = directory / ref.name
            destination.mkdir()
            helm(
                target,
                "pull",
                ref.chart,
                "--version",
                ref.version,
                "--destination",
                str(destination),
            )
            packages = list(destination.glob("*.tgz"))
            if len(packages) != 1:
                raise RuntimeError(
                    f"helm pull of {ref.label()} wrote {len(packages)} packages"
                )
            return packages[0]
        case _:
            assert_never(ref)


def prepare_application_charts(
    target: ExecutionTarget,
    refs: Sequence[ChartRef],
    values: Mapping[str, Mapping[str, object]],
    directory: Path,
) -> list[ApplicationChart]:
    """Download each published chart once, and write its values, into directory."""
    return [
        ApplicationChart(
            name=ref.name,
            package=_pull_chart(target, ref, directory),
            values_file=_write_application_values(directory, ref.name, values),
        )
        for ref in refs
    ]


def _values_args(chart: ApplicationChart) -> list[str]:
    return [] if chart.values_file is None else ["-f", str(chart.values_file)]


def application_install_args(
    target: ExecutionTarget, chart: ApplicationChart
) -> list[str]:
    return [
        "helm",
        "upgrade",
        "--install",
        chart.name,
        str(chart.package),
        "--namespace",
        target.namespace,
        "--kubeconfig",
        str(target.kubeconfig),
        "--kube-context",
        target.context,
        "--wait",
        # Image preload runs first, so this measures readiness rather than downloads.
        f"--timeout={APP_HELM_TIMEOUT}",
        # The chart is the source of truth on every create. Without this, a field another manager changed since the
        # last install (e.g. a test scaling a Deployment through its scale subresource) fails the upgrade.
        "--server-side=true",
        "--force-conflicts",
        *_values_args(chart),
    ]


_POD_CONTAINER_LISTS = ("containers", "initContainers", "ephemeralContainers")


def _pod_images(node: object) -> Iterator[str]:
    """Every container image in a manifest, at any depth of pod template nesting."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in _POD_CONTAINER_LISTS and isinstance(value, list):
                for container in value:
                    if isinstance(container, dict) and isinstance(
                        image := container.get("image"), str
                    ):
                        yield image
            yield from _pod_images(value)
    elif isinstance(node, list):
        for item in node:
            yield from _pod_images(item)


def rendered_images(manifests: str) -> set[str]:
    return {
        image
        for document in yaml.safe_load_all(manifests)
        for image in _pod_images(document)
    }


def application_images(
    target: ExecutionTarget, charts: Sequence[ApplicationChart]
) -> set[str]:
    """The images the Applications' charts reference, hooks included, as installed."""
    images: set[str] = set()
    for chart in charts:
        rendered = helm(
            target,
            "template",
            chart.name,
            str(chart.package),
            "--namespace",
            target.namespace,
            *_values_args(chart),
            capture_stdout=True,
        )
        images |= rendered_images(rendered.stdout)
    return images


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
    target: ExecutionTarget, charts: Sequence[ApplicationChart]
) -> None:
    if not charts:
        return
    resolve("helm")
    processes: set[subprocess.Popen[str]] = set()
    try:
        for chart in charts:
            process = subprocess.Popen(
                application_install_args(target, chart),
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
