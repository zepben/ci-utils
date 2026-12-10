"""Kubernetes commands bound to one Environment execution target."""

import subprocess
from dataclasses import dataclass
from importlib.resources import as_file, files
from typing import NotRequired, TypedDict

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from zep_dev.development_environments.names import NonEmptyStr
from zep_dev.development_environments.target import (
    ExecutionTarget,
    kubernetes_environment,
)
from zep_dev.infrastructure.execution import CommandResult, execute


class ResourceMetadata(TypedDict):
    name: str
    namespace: NotRequired[str]
    labels: NotRequired[dict[str, str]]


class KubernetesObject(TypedDict):
    apiVersion: str
    kind: str
    metadata: ResourceMetadata
    spec: NotRequired[dict[str, object]]
    type: NotRequired[str]
    stringData: NotRequired[dict[str, str]]
    data: NotRequired[dict[str, str]]


@dataclass(frozen=True)
class ServiceAddress:
    """Where in-cluster clients reach one port of a Kubernetes Service."""

    service: str
    namespace: str
    port: int

    @property
    def host(self) -> str:
        return f"{self.service}.{self.namespace}.svc.cluster.local"


def kubectl(
    target: ExecutionTarget,
    *args: str,
    capture_stdout: bool = False,
    input: str | None = None,
    sensitive: bool = False,
    timeout: float | None = None,
) -> CommandResult:
    result = execute(
        "kubectl",
        f"--kubeconfig={target.kubeconfig}",
        f"--context={target.context}",
        *args,
        capture_stdout=capture_stdout,
        capture_stderr=sensitive,
        check=not sensitive,
        input=input,
        env=kubernetes_environment(target),
        timeout=timeout,
    )
    if sensitive and result.returncode:
        raise subprocess.CalledProcessError(
            result.returncode, ["kubectl", "<sensitive input>"]
        )
    return result


def resource_exists(
    target: ExecutionTarget,
    resource: str,
    name: str,
    *,
    namespace: str | None = None,
) -> bool:
    args = ["get", resource, name, "--ignore-not-found", "--output=name"]
    if namespace is not None:
        args.append(f"--namespace={namespace}")
    return bool(kubectl(target, *args, capture_stdout=True).stdout.strip())


def ensure_namespace(target: ExecutionTarget, namespace: str) -> None:
    if not resource_exists(target, "namespace", namespace):
        kubectl(target, "create", "namespace", namespace)


# Cloud StorageClass names that charts and generated workloads hardcode, backed by Kind's local-path provisioner:
# ebs-sc on AWS, managed and managed-csi on Azure.
_BUILTIN_STORAGE_CLASSES = (
    "storageclass-ebs-sc.yaml",
    "storageclass-managed.yaml",
    "storageclass-managed-csi.yaml",
)


def apply_builtin_storage_classes(target: ExecutionTarget) -> None:
    resources = files("zep_dev.resources")
    for name in _BUILTIN_STORAGE_CLASSES:
        with as_file(resources.joinpath(name)) as path:
            kubectl(target, "apply", "-f", str(path))


# Bounds every observation, so a stalled API server cannot outlast a caller's deadline.
_REQUEST_TIMEOUT = "--request-timeout=10s"
_PROCESS_TIMEOUT_SECONDS = 15


class ServiceMetadata(BaseModel):
    model_config = ConfigDict(strict=True)

    name: NonEmptyStr
    namespace: NonEmptyStr


class ServicePort(BaseModel):
    model_config = ConfigDict(strict=True)

    port: int
    name: str = ""
    protocol: str = "TCP"
    nodePort: int | None = None


class ServiceSpec(BaseModel):
    model_config = ConfigDict(strict=True)

    externalTrafficPolicy: str = "Cluster"
    ports: list[ServicePort] = Field(default_factory=list)


class Service(BaseModel):
    model_config = ConfigDict(strict=True)

    metadata: ServiceMetadata
    spec: ServiceSpec


class _ServiceList(BaseModel):
    model_config = ConfigDict(strict=True)

    items: list[Service]


def observe_services(target: ExecutionTarget) -> list[Service]:
    result = kubectl(
        target,
        "get",
        "services",
        "--all-namespaces",
        "--output=json",
        _REQUEST_TIMEOUT,
        capture_stdout=True,
        timeout=_PROCESS_TIMEOUT_SECONDS,
    )
    try:
        return _ServiceList.model_validate_json(result.stdout).items
    except ValidationError as error:
        raise ValueError("Kubernetes returned invalid Services") from error


class _ObjectName(BaseModel):
    model_config = ConfigDict(strict=True)

    name: NonEmptyStr


class _PodSpec(BaseModel):
    model_config = ConfigDict(strict=True)

    nodeName: str = ""


class _PodCondition(BaseModel):
    model_config = ConfigDict(strict=True)

    type: str
    status: str


class _PodStatus(BaseModel):
    model_config = ConfigDict(strict=True)

    conditions: list[_PodCondition] = Field(default_factory=list)


class _OwnerReference(BaseModel):
    model_config = ConfigDict(strict=True)

    uid: NonEmptyStr
    controller: bool = False


class _PodMetadata(_ObjectName):
    uid: NonEmptyStr
    ownerReferences: list[_OwnerReference] = Field(default_factory=list)


class Pod(BaseModel):
    model_config = ConfigDict(strict=True)

    metadata: _PodMetadata
    spec: _PodSpec = Field(default_factory=_PodSpec)
    status: _PodStatus = Field(default_factory=_PodStatus)

    def is_controlled_by(self, uid: str) -> bool:
        return any(
            owner.controller and owner.uid == uid
            for owner in self.metadata.ownerReferences
        )

    @property
    def ready(self) -> bool:
        return any(
            condition.type == "Ready" and condition.status == "True"
            for condition in self.status.conditions
        )


class _PodList(BaseModel):
    model_config = ConfigDict(strict=True)

    items: list[Pod]


class _InvolvedObject(_ObjectName):
    kind: str
    uid: str = ""


class Event(BaseModel):
    model_config = ConfigDict(strict=True)

    involvedObject: _InvolvedObject
    reason: str = ""
    message: str = ""


class _EventList(BaseModel):
    model_config = ConfigDict(strict=True)

    items: list[Event]


def observe_pods(target: ExecutionTarget, selector: str) -> list[Pod]:
    result = kubectl(
        target,
        "get",
        "pods",
        f"--namespace={target.namespace}",
        f"--selector={selector}",
        "--output=json",
        _REQUEST_TIMEOUT,
        capture_stdout=True,
        timeout=_PROCESS_TIMEOUT_SECONDS,
    )
    try:
        return _PodList.model_validate_json(result.stdout).items
    except ValidationError as error:
        raise ValueError("Kubernetes returned invalid Pods") from error


def observe_warning_events(target: ExecutionTarget) -> list[Event]:
    """Warning events in the Environment namespace, for any object."""
    result = kubectl(
        target,
        "get",
        "events",
        f"--namespace={target.namespace}",
        "--field-selector=type=Warning",
        "--output=json",
        _REQUEST_TIMEOUT,
        capture_stdout=True,
        timeout=_PROCESS_TIMEOUT_SECONDS,
    )
    try:
        return _EventList.model_validate_json(result.stdout).items
    except ValidationError as error:
        raise ValueError("Kubernetes returned invalid Events") from error
