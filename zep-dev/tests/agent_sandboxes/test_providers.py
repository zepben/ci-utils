import hashlib
from pathlib import Path

import pytest
import yaml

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


def test_github_token_file_uses_xdg_config_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    token = tmp_path / "zep-dev/credentials/github-token"
    token.parent.mkdir(parents=True)
    token.write_text("ghp_secret\n")

    provider = read(GITHUB)

    assert provider.name == GITHUB.profile()[0]
    assert provider.credentials["GITHUB_TOKEN"].get_secret_value() == "ghp_secret"


def test_environment_credentials_take_precedence_over_files(
    credentials_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (credentials_dir / "github-token").write_text("file-token")
    (credentials_dir / "nexus-credentials").write_text("invalid")
    monkeypatch.setenv("GITHUB_TOKEN", "env-token")
    monkeypatch.setenv("NEXUS_USERNAME", "user")
    monkeypatch.setenv("NEXUS_PASSWORD", "pass:word")

    assert read(GITHUB).credentials["GITHUB_TOKEN"].get_secret_value() == "env-token"
    nexus = read(NEXUS).credentials
    assert nexus["NEXUS_USERNAME"].get_secret_value() == "user"
    assert nexus["NEXUS_PASSWORD"].get_secret_value() == "pass:word"


@pytest.mark.parametrize(
    ("provided", "missing"),
    [("NEXUS_USERNAME", "NEXUS_PASSWORD"), ("NEXUS_PASSWORD", "NEXUS_USERNAME")],
)
def test_partial_nexus_environment_never_falls_back_to_file(
    credentials_dir: Path, monkeypatch: pytest.MonkeyPatch, provided: str, missing: str
) -> None:
    (credentials_dir / "nexus-credentials").write_text("user:password")
    monkeypatch.setenv(provided, "secret")

    with pytest.raises(ZepDevError, match=missing) as error:
        read(NEXUS)
    assert "secret" not in str(error.value)


def test_blank_environment_token_is_an_error_even_with_a_token_file(
    credentials_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (credentials_dir / "github-token").write_text("file-token")
    monkeypatch.setenv("GITHUB_TOKEN", " ")
    with pytest.raises(ZepDevError, match="GITHUB_TOKEN"):
        read(GITHUB)


def test_nexus_password_can_contain_colons(credentials_dir: Path) -> None:
    (credentials_dir / "nexus-credentials").write_text("user:pass:with:colons\n")
    credentials = read(NEXUS).credentials
    assert credentials["NEXUS_USERNAME"].get_secret_value() == "user"
    assert credentials["NEXUS_PASSWORD"].get_secret_value() == "pass:with:colons"


@pytest.mark.parametrize("text", ["user", "user:", ":pass"])
def test_nexus_credentials_without_username_and_password_are_refused(
    credentials_dir: Path, text: str
) -> None:
    (credentials_dir / "nexus-credentials").write_text(text)
    with pytest.raises(ZepDevError, match="username:password"):
        read(NEXUS)


def test_empty_credential_file_is_refused(credentials_dir: Path) -> None:
    (credentials_dir / "github-token").write_text("\n")
    with pytest.raises(ZepDevError, match="github-token is empty"):
        read(GITHUB)
