import json
import os
from pathlib import Path

import psycopg
import pytest
from tenacity import retry, retry_if_exception_type, stop_after_delay, wait_fixed

pytestmark = pytest.mark.integration


def described_address(service: str, port: str) -> str:
    """The `host:port` that `environment describe` reports for a Service port."""
    path = os.environ.get("INTEGRATION_ENVIRONMENT")
    assert path, "INTEGRATION_ENVIRONMENT is not set; run make integration-test"
    description = json.loads(Path(path).read_text(encoding="utf-8"))
    namespace = description["kubernetes"]["namespace"]
    addresses = description.get("addresses", {})
    address = addresses.get(namespace, {}).get(service, {}).get(port)
    assert isinstance(address, str), (
        f"describe published no {namespace}/{service}:{port}; it lists {addresses}"
    )
    return address


@retry(
    retry=retry_if_exception_type(psycopg.OperationalError),
    stop=stop_after_delay(30),
    wait=wait_fixed(1),
    reraise=True,
)
def connect_to_input(address: str) -> psycopg.Connection[tuple[object, ...]]:
    # The database can be ready before its NodePort accepts connections.
    host, port = address.rsplit(":", 1)
    return psycopg.connect(
        host=host,
        port=port,
        dbname="input",
        user="app_owner",
        password="local-test-only",
        connect_timeout=3,
    )


def test_described_postgres_serves_the_declared_databases() -> None:
    with connect_to_input(described_address("postgres", "postgresql")) as connection:
        databases = connection.execute(
            "SELECT datname, pg_get_userbyid(datdba) FROM pg_database "
            "WHERE datname IN ('app', 'input') ORDER BY datname"
        ).fetchall()
    assert databases == [("app", "app_owner"), ("input", "app_owner")]
