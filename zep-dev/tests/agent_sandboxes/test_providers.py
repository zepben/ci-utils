import hashlib
from pathlib import Path

import pytest
import yaml

from tests.support.credentials import write_maven_settings, write_registry_login
from zep_dev.agent_sandboxes import providers
from zep_dev.agent_sandboxes.providers import GITHUB, NEXUS, PROVIDER_KINDS
from zep_dev.agent_sandboxes.resources import resource
from zep_dev.errors import ZepDevError


def read(kind: providers.ProviderKind) -> providers.NewProvider:
    [provider] = providers.new_providers({kind: kind.profile()[0]})
    return provider


@pytest.mark.parametrize("kind", PROVIDER_KINDS, ids=lambda kind: kind.name)
def test_provider_profile_is_named_by_a_hash_of_its_content(
    kind: providers.ProviderKind,
) -> None:
    content = resource(f"{kind.name}-provider-profile.yaml").read_bytes()
    profile, document = kind.profile()
    digest = hashlib.sha256(content).hexdigest()[:8]
    assert profile == f"zep-dev-{kind.name}-{digest}"
    assert document.startswith(f"id: {profile}\n")


@pytest.mark.parametrize("kind", PROVIDER_KINDS, ids=lambda kind: kind.name)
def test_provider_profiles_allow_only_reads(kind: providers.ProviderKind) -> None:
    profile = yaml.safe_load(resource(f"{kind.name}-provider-profile.yaml").read_text())
    # Git's fetch is a POST to git-upload-pack; its push, git-receive-pack, is not allowed.
    # containerd's registry token request is a POST to /token, which GHCR answers with 405.
    reading_posts = {
        "github.com": {"method": "POST", "path": "/**/git-upload-pack"},
        "ghcr.io": {"method": "POST", "path": "/token"},
    }
    for endpoint in profile["endpoints"]:
        if "rules" in endpoint:
            assert all(
                rule["allow"]["method"] in {"GET", "HEAD", "OPTIONS"}
                or rule["allow"] == reading_posts.get(endpoint["host"])
                for rule in endpoint["rules"]
            ), endpoint["host"]
        else:
            assert endpoint["access"] == "read-only", endpoint["host"]


def test_github_provider_also_serves_ghcr_as_ci_does() -> None:
    profile = yaml.safe_load(resource("github-provider-profile.yaml").read_text())
    assert "ghcr.io" in {endpoint["host"] for endpoint in profile["endpoints"]}


def test_github_uses_docker_when_podman_has_only_unrelated_logins(
    isolated_home: Path,
) -> None:
    write_registry_login(
        isolated_home / ".config/containers/auth.json",
        registry="example.org",
        password="unrelated",
    )
    write_registry_login(isolated_home / ".docker/config.json", password="docker-token")

    provider = read(GITHUB)

    assert provider.source == "~/.docker/config.json (ghcr.io)"
    assert provider.credentials["GITHUB_TOKEN"].get_secret_value() == "docker-token"


def test_podman_runtime_login_precedes_persistent_login(
    tmp_path: Path, isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    runtime = tmp_path / "containers/auth.json"
    write_registry_login(runtime, password="runtime-token")
    write_registry_login(
        isolated_home / ".config/containers/auth.json", password="persistent-token"
    )

    provider = read(GITHUB)

    assert provider.source == f"{runtime} (ghcr.io)"
    assert provider.credentials["GITHUB_TOKEN"].get_secret_value() == "runtime-token"


def test_github_reports_the_registry_error_and_the_environment_override(
    isolated_home: Path,
) -> None:
    path = isolated_home / ".config/containers/auth.json"
    path.parent.mkdir(parents=True)
    path.write_text("bad-secret")

    with pytest.raises(
        ZepDevError, match="invalid container registry configuration"
    ) as error:
        read(GITHUB)

    message = str(error.value)
    assert str(path) in message
    assert "GITHUB_TOKEN" in message
    assert "bad-secret" not in message


def test_github_token_takes_precedence_over_registry_login(
    podman_auth: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "env-token")
    provider = read(GITHUB)
    assert provider.source == "GITHUB_TOKEN"
    assert provider.credentials["GITHUB_TOKEN"].get_secret_value() == "env-token"


def test_nexus_environment_takes_precedence_over_maven_settings(
    maven_settings: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEXUS_USERNAME", "env-user")
    monkeypatch.setenv("NEXUS_PASSWORD", "pass:word")

    provider = read(NEXUS)

    assert provider.source == "NEXUS_USERNAME and NEXUS_PASSWORD"
    assert provider.credentials["NEXUS_USERNAME"].get_secret_value() == "env-user"
    assert provider.credentials["NEXUS_PASSWORD"].get_secret_value() == "pass:word"


@pytest.mark.parametrize(
    ("provided", "missing"),
    [("NEXUS_USERNAME", "NEXUS_PASSWORD"), ("NEXUS_PASSWORD", "NEXUS_USERNAME")],
)
def test_partial_nexus_environment_never_falls_back_to_file(
    maven_settings: Path, monkeypatch: pytest.MonkeyPatch, provided: str, missing: str
) -> None:
    monkeypatch.setenv(provided, "secret")

    with pytest.raises(ZepDevError, match=missing) as error:
        read(NEXUS)
    assert "secret" not in str(error.value)


def test_blank_environment_token_is_an_error_even_with_a_registry_login(
    podman_auth: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", " ")
    with pytest.raises(ZepDevError, match="GITHUB_TOKEN"):
        read(GITHUB)


def test_nexus_selects_the_named_server_in_namespaced_maven_settings(
    isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    maven_settings = isolated_home / ".m2/settings.xml"
    maven_settings.parent.mkdir()
    monkeypatch.setenv("MAVEN_USER", "developer")
    monkeypatch.setenv("MAVEN_PASS", "secret:password")
    maven_settings.write_text("""
    <settings xmlns="http://maven.apache.org/SETTINGS/1.0.0"><servers>
        <server><id>other</id><username>wrong</username><password>wrong</password></server>
        <server><id>zepben-maven</id>
            <username>${env.MAVEN_USER}</username><password>${env.MAVEN_PASS}</password>
        </server>
    </servers></settings>""")
    credentials = read(NEXUS).credentials
    assert credentials["NEXUS_USERNAME"].get_secret_value() == "developer"
    assert credentials["NEXUS_PASSWORD"].get_secret_value() == "secret:password"


@pytest.mark.parametrize(
    ("password", "reason"),
    [
        ("", "missing password"),
        ("{encrypted-secret}", "encrypted password"),
        ("${secret}", "unsupported expression in password"),
        ("${env.MISSING_TEST_SECRET}", "MISSING_TEST_SECRET is unset or empty"),
    ],
)
def test_unavailable_maven_password_names_the_reason_and_override_without_disclosing_values(
    isolated_home: Path, password: str, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MISSING_TEST_SECRET", raising=False)
    write_maven_settings(isolated_home / ".m2/settings.xml", password=password)

    with pytest.raises(ZepDevError, match=reason) as error:
        read(NEXUS)

    assert "NEXUS_USERNAME and NEXUS_PASSWORD" in str(error.value)
    assert "secret" not in str(error.value)


@pytest.mark.parametrize(
    ("settings", "reason"),
    [
        ("<invalid", "invalid Maven settings XML"),
        ("<settings/>", "no matching Maven server"),
    ],
)
def test_missing_maven_server_or_invalid_xml_names_the_required_server(
    isolated_home: Path, settings: str, reason: str
) -> None:
    path = isolated_home / ".m2/settings.xml"
    path.parent.mkdir()
    path.write_text(settings)
    with pytest.raises(ZepDevError, match=reason) as error:
        read(NEXUS)
    assert "zepben-maven" in str(error.value)
