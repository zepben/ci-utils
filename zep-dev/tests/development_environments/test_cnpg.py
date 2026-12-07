from pathlib import Path

import yaml

from tests.support.execution import FakeExecuteFactory
from zep_dev.development_environments import cnpg, kubernetes
from zep_dev.development_environments.services import CnpgService
from zep_dev.development_environments.target import execution_target


def test_cnpg_commands_and_manifests_use_selected_target(
    tmp_path: Path, fake_execute: FakeExecuteFactory
) -> None:
    target = execution_target("integration", environ={"XDG_STATE_HOME": str(tmp_path)})
    applied = fake_execute(kubernetes).on("kubectl")
    service = CnpgService.model_validate(
        {
            "type": "cnpg",
            "namespace": "databases",
            "database": "eas",
            "owner": "eas",
            "password": "private",
            "spec": {"instances": 1},
        }
    )
    cnpg.apply_cnpg_service(target, "postgres", service)
    manifests = {
        document["kind"]: document
        for command in applied.calls
        if isinstance(content := command.kwargs.get("input"), str)
        for document in [yaml.safe_load(content)]
    }
    [wait] = [command for command in applied.calls if "wait" in command.args]

    assert set(manifests) == {"Secret", "Cluster"}
    assert manifests["Cluster"]["metadata"]["name"] == "postgres"
    assert all(
        document["metadata"]["namespace"] == "databases"
        for document in manifests.values()
    )
    assert "--namespace=databases" in wait.args
    for command in applied.calls:
        assert f"--kubeconfig={target.kubeconfig}" in command.args
        assert f"--context={target.context}" in command.args


def test_cnpg_address_is_read_write_service_on_postgres_port(tmp_path: Path) -> None:
    target = execution_target("integration", environ={"XDG_STATE_HOME": str(tmp_path)})
    service = CnpgService.model_validate(
        {
            "type": "cnpg",
            "database": "eas",
            "owner": "eas",
            "password": "private",
            "spec": {},
        }
    )
    address = cnpg.address(target, "eas-db", service)
    assert address.host == "eas-db-rw.integration.svc.cluster.local"
    assert address.port == 5432


def test_image_catalog_generates_catalog_and_cluster_reference(tmp_path: Path) -> None:
    target = execution_target("integration", environ={"XDG_STATE_HOME": str(tmp_path)})
    service = CnpgService.model_validate(
        {
            "type": "cnpg",
            "database": "eas",
            "owner": "eas",
            "password": "private",
            "image_catalog": {"major": 18, "image": "postgres:18"},
            "spec": {},
        }
    )
    initial, _ = cnpg.cnpg_manifests(target, "eas-db", service)
    manifests = {document["kind"]: document for document in initial}

    assert manifests["ImageCatalog"]["spec"]["images"] == [
        {"major": 18, "image": "postgres:18"}
    ]
    assert manifests["Cluster"]["spec"]["imageCatalogRef"] == {
        "apiGroup": "postgresql.cnpg.io",
        "kind": "ImageCatalog",
        "name": manifests["ImageCatalog"]["metadata"]["name"],
        "major": 18,
    }
