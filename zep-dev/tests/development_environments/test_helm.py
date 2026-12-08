import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from tests.support.charts import renders_manifests, values_layers
from tests.support.execution import FakeExecuteFactory, option_value
from zep_dev.development_environments import helm
from zep_dev.development_environments.chart_sources import VersionChartRef
from zep_dev.development_environments.services import HelmService
from zep_dev.development_environments.target import execution_target


def test_parallel_application_processes_receive_their_own_target_and_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(helm, "resolve", lambda _name: None)
    monkeypatch.setenv("KUBECONFIG", "/hostile/default")
    launched: list[tuple[list[str], dict[str, str], list[Any]]] = []
    values = {"eas": {"image": {"tag": "eas-1"}}, "hcs": {"image": {"tag": "hcs-2"}}}

    class FinishedProcess:
        returncode = 0

        def __init__(self, args: list[str]) -> None:
            self.args = args

        def communicate(self, timeout: float | None = None) -> tuple[str, str]:
            return "", ""

    def launch(args: list[str], **kwargs: Any) -> FinishedProcess:
        launched.append((args, kwargs["env"], values_layers(args)))
        return FinishedProcess(args)

    monkeypatch.setattr(subprocess, "Popen", launch)
    refs = [
        VersionChartRef(name="eas", version="1.0", source="version"),
        VersionChartRef(name="hcs", version="1.0", source="version"),
    ]
    for name in ("first", "second"):
        target = execution_target(name, environ={"XDG_STATE_HOME": str(tmp_path)})
        helm.install_applications(target, refs, values)
    assert len(launched) == 4
    for name in ("first", "second"):
        calls = [
            (args, env, layers)
            for args, env, layers in launched
            if option_value(args, "--kube-context") == f"kind-zep-dev-{name}"
        ]
        assert len(calls) == len(refs)
        target = execution_target(name, environ={"XDG_STATE_HOME": str(tmp_path)})
        assert {args[3] for args, _env, _layers in calls} == {ref.name for ref in refs}
        for args, env, layers in calls:
            assert layers == [values[args[3]]]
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
    refs = [
        VersionChartRef(name="eas", version="1.0", source="version"),
        VersionChartRef(name="hcs", version="1.0", source="version"),
    ]
    with pytest.raises(subprocess.CalledProcessError):
        helm.install_applications(target, refs, {})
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
        layers.extend(values_layers(args))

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


def test_application_render_selects_the_chart_and_values_install_uses(
    tmp_path: Path, fake_execute: FakeExecuteFactory
) -> None:
    target = execution_target("integration", environ={"XDG_STATE_HOME": str(tmp_path)})
    ref = VersionChartRef(name="eas", version="1.0", source="version")
    values = {"image": {"tag": "sha-1"}}
    rendered: list[list[Any]] = []
    write_manifests = renders_manifests("---\nkind: Deployment\n")

    def render_template(args: tuple[str, ...], kwargs: dict[str, object]) -> None:
        rendered.append(values_layers(args))
        write_manifests(args, kwargs)

    calls = fake_execute(helm).on(
        "helm",
        "template",
        # Helm's notice for an OCI chart whose version has a `+`.
        stdout=(
            "Pulled: ghcr.io/zepben/charts/eas:1.0_abc\n"
            "Digest: sha256:0\n"
            "ghcr.io/zepben/charts/eas:1.0_abc contains an underscore.\n"
        ),
        hook=render_template,
    )

    assert helm.render_application(target, ref, values) == "---\nkind: Deployment\n"

    [render] = calls.calls
    install = helm.application_install_args(target, ref)
    assert render.args[2:4] == tuple(install[3:5]) == ("eas", ref.chart)
    for option in ("--version", "--namespace"):
        assert option_value(render.args, option) == option_value(install, option)
    assert rendered == [[values]]
    assert "--no-hooks" in render.args and "--no-hooks" not in install
    assert not {"--kubeconfig", "--kube-context"} & set(render.args)


def test_service_render_uses_install_selection_without_argo_overlay(
    tmp_path: Path, fake_execute: FakeExecuteFactory
) -> None:
    target = execution_target("integration", environ={"XDG_STATE_HOME": str(tmp_path)})
    service = HelmService.model_validate(
        {
            "type": "helm",
            "chart": "cloudnative-pg",
            "repository": "https://example.org/charts",
            "version": "0.28.0",
            "namespace": "cnpg-system",
            "values": {"replicaCount": 1},
        }
    )
    rendered: list[list[Any]] = []
    calls = fake_execute(helm).on(
        "helm",
        "template",
        hook=lambda args, _kwargs: rendered.append(values_layers(args)),
    )

    helm.render_service(target, "cnpg", service)

    [render] = calls.calls
    assert render.args[2:4] == ("cnpg", "cloudnative-pg")
    assert option_value(render.args, "--namespace") == "cnpg-system"
    assert option_value(render.args, "--version") == "0.28.0"
    assert option_value(render.args, "--repo") == "https://example.org/charts"
    assert rendered == [[service.values]]
