import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from tests.support.execution import FakeExecuteFactory, option_value
from zep_dev.development_environments import helm
from zep_dev.development_environments.chart_sources import VersionChartRef
from zep_dev.development_environments.distributions import APP_HELM_TIMEOUT
from zep_dev.development_environments.local_charts import LocalChartRef
from zep_dev.development_environments.services import HelmService
from zep_dev.development_environments.target import execution_target


def test_parallel_application_processes_receive_their_own_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(helm, "resolve", lambda _name: None)
    monkeypatch.setenv("KUBECONFIG", "/hostile/default")
    launched: list[tuple[list[str], dict[str, str]]] = []

    class FinishedProcess:
        returncode = 0

        def __init__(self, args: list[str]) -> None:
            self.args = args

        def communicate(self, timeout: float | None = None) -> tuple[str, str]:
            return "", ""

    def launch(args: list[str], **kwargs: Any) -> FinishedProcess:
        launched.append((args, kwargs["env"]))
        return FinishedProcess(args)

    monkeypatch.setattr(subprocess, "Popen", launch)
    charts = [
        helm.ApplicationChart("eas", tmp_path / "eas-1.0.tgz"),
        helm.ApplicationChart("hcs", tmp_path / "hcs-1.0.tgz"),
    ]
    for name in ("first", "second"):
        target = execution_target(name, environ={"XDG_STATE_HOME": str(tmp_path)})
        helm.install_applications(target, charts)
    assert len(launched) == 4
    for name in ("first", "second"):
        calls = [
            (args, env)
            for args, env in launched
            if option_value(args, "--kube-context") == f"kind-zep-dev-{name}"
        ]
        assert len(calls) == len(charts)
        target = execution_target(name, environ={"XDG_STATE_HOME": str(tmp_path)})
        for args, env in calls:
            assert option_value(args, "--kubeconfig") == str(target.kubeconfig)
            assert option_value(args, "--kube-context") == target.context
            assert env["KUBECONFIG"] == str(target.kubeconfig)
    assert os.environ["KUBECONFIG"] == "/hostile/default"


def test_failed_application_install_stops_sibling_processes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = execution_target("failed", environ={"XDG_STATE_HOME": str(tmp_path)})
    monkeypatch.setattr(helm, "resolve", lambda _name: None)
    stopped: list[int] = []

    class Process:
        def __init__(self, args: list[str], pid: int, returncode: int) -> None:
            self.args = args
            self.pid = pid
            self.returncode = returncode

        def communicate(self, timeout: float | None = None) -> tuple[str, str]:
            if self.returncode == 0 and not stopped:
                raise subprocess.TimeoutExpired(self.args, timeout or 0.1)
            return "", "failure" if self.returncode else ""

    processes = [Process(["helm", "eas"], 101, 1), Process(["helm", "hcs"], 102, 0)]
    monkeypatch.setattr(subprocess, "Popen", lambda *_args, **_kwargs: processes.pop(0))
    monkeypatch.setattr(os, "killpg", lambda pid, _signal: stopped.append(pid))
    charts = [
        helm.ApplicationChart("eas", tmp_path / "eas-1.0.tgz"),
        helm.ApplicationChart("hcs", tmp_path / "hcs-1.0.tgz"),
    ]
    with pytest.raises(subprocess.CalledProcessError):
        helm.install_applications(target, charts)
    assert 102 in stopped


def test_helm_service_values_layers_and_target(
    tmp_path: Path, fake_execute: FakeExecuteFactory
) -> None:
    target = execution_target("integration", environ={"XDG_STATE_HOME": str(tmp_path)})
    service = HelmService.model_validate(
        {
            "type": "helm",
            "chart": "argo-cd",
            "repository": "https://example.org/charts",
            "version": "1",
            "values": {"configs": {"cm": {"a": "base"}}},
        }
    )
    overlay = {"configs": {"cm": {"a": "overlay"}}}
    layers: list[dict[str, Any]] = []

    def inspect(args: tuple[str, ...], _kwargs: dict[str, object]) -> None:
        for index, argument in enumerate(args):
            if argument == "-f":
                layers.append(yaml.safe_load(Path(args[index + 1]).read_text()))

    calls = fake_execute(helm).on("helm", "install", hook=inspect)
    helm.install_service(target, "argo", service, overlay)
    assert layers == [service.values, overlay]
    [install] = calls.calls
    assert "--labels" not in install.args
    assert option_value(install.args, "--kubeconfig") == str(target.kubeconfig)
    assert option_value(install.args, "--kube-context") == target.context


@pytest.mark.parametrize(
    "response",
    [
        "{}",
        "[null]",
        '[{"namespace": 123, "name": "app", "status": "deployed"}]',
        '[{"namespace": "default", "name": false, "status": "deployed"}]',
        '[{"namespace": "default", "status": "deployed"}]',
        '[{"namespace": "default", "name": "app"}]',
    ],
    ids=[
        "not-a-list",
        "not-a-release",
        "invalid-namespace",
        "invalid-name",
        "missing-name",
        "missing-status",
    ],
)
def test_release_statuses_rejects_invalid_response(
    tmp_path: Path, fake_execute: FakeExecuteFactory, response: str
) -> None:
    target = execution_target("integration", environ={"XDG_STATE_HOME": str(tmp_path)})
    fake_execute(helm).on("helm", "list", stdout=response)
    with pytest.raises(ValidationError):
        helm.release_statuses(target)


RENDERED_APPLICATION = """\
apiVersion: apps/v1
kind: Deployment
spec:
  template:
    spec:
      initContainers:
        - name: migrate
          image: ghcr.io/zepben/migrate:2
      containers:
        - name: app
          image: ghcr.io/zepben/eas:1.0.0
---
apiVersion: batch/v1
kind: CronJob
spec:
  jobTemplate:
    spec:
      template:
        spec:
          containers:
            - name: report
              image: busybox:1.36
---
apiVersion: v1
kind: ConfigMap
data:
  image: not-a-container
"""


def test_application_images_are_every_pod_template_image_rendered_as_installed(
    tmp_path: Path, fake_execute: FakeExecuteFactory
) -> None:
    target = execution_target("integration", environ={"XDG_STATE_HOME": str(tmp_path)})
    chart = helm.ApplicationChart(
        "eas", tmp_path / "eas-1.0.0.tgz", tmp_path / "eas-values.yaml"
    )
    calls = fake_execute(helm).on("helm", "template", stdout=RENDERED_APPLICATION)
    images = helm.application_images(target, [chart])
    assert images == {
        "ghcr.io/zepben/migrate:2",
        "ghcr.io/zepben/eas:1.0.0",
        "busybox:1.36",
    }
    [render] = calls.calls
    install = helm.application_install_args(target, chart)
    assert render.args[2:4] == tuple(install[3:5])  # Release name and package.
    assert option_value(render.args, "-f") == option_value(install, "-f")
    assert option_value(render.args, "--namespace") == target.namespace
    assert option_value(render.args, "--kube-context") == target.context


def test_published_application_chart_is_downloaded_once_for_render_and_install(
    tmp_path: Path, fake_execute: FakeExecuteFactory
) -> None:
    target = execution_target("integration", environ={"XDG_STATE_HOME": str(tmp_path)})
    ref = VersionChartRef(name="eas", version="1.0.0", source="version")

    def write_package(args: tuple[str, ...], _kwargs: dict[str, object]) -> None:
        (Path(option_value(args, "--destination")) / "eas-1.0.0.tgz").write_bytes(b"")

    calls = (
        fake_execute(helm)
        .on("helm", "pull", hook=write_package)
        .on("helm", "template", stdout=RENDERED_APPLICATION)
    )
    [chart] = helm.prepare_application_charts(
        target, [ref], {"eas": {"replicas": 1}}, tmp_path
    )
    helm.application_images(target, [chart])
    install = helm.application_install_args(target, chart)
    [pull] = calls.calls_for("helm", "pull")
    assert pull.args[2] == ref.chart
    assert option_value(pull.args, "--version") == ref.version
    assert option_value(pull.args, "--kube-context") == target.context
    assert chart.package == tmp_path / "eas" / "eas-1.0.0.tgz"
    assert install[4] == str(chart.package)
    assert "--version" not in install
    assert chart.values_file is not None
    assert yaml.safe_load(chart.values_file.read_text()) == {"replicas": 1}
    assert option_value(install, "-f") == str(chart.values_file)
    assert len(calls.calls) == 2  # One pull, one render; the install reuses both.


def test_application_without_values_installs_without_a_values_file(
    tmp_path: Path,
) -> None:
    ref = LocalChartRef(
        name="hcs", version="1.0.0", repo=tmp_path, package=tmp_path / "hcs.tgz"
    )
    target = execution_target("integration", environ={"XDG_STATE_HOME": str(tmp_path)})
    [chart] = helm.prepare_application_charts(target, [ref], {"hcs": {}}, tmp_path)
    assert chart == helm.ApplicationChart("hcs", ref.package)
    assert "-f" not in helm.application_install_args(target, chart)


def test_application_install_timeout_follows_image_preload(tmp_path: Path) -> None:
    target = execution_target("integration")
    args = helm.application_install_args(
        target, helm.ApplicationChart("eas", tmp_path / "eas.tgz")
    )
    assert "--wait" in args
    assert option_value(args, "--timeout") == APP_HELM_TIMEOUT
