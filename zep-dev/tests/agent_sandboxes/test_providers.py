import hashlib
import io
from pathlib import Path

import pytest
import yaml

from zep_dev.agent_sandboxes import providers
from zep_dev.agent_sandboxes.providers import GITHUB, NEXUS, PROVIDER_KINDS
from zep_dev.agent_sandboxes.resources import resource
from zep_dev.errors import ZepDevError


def read(
    kind: providers.ProviderKind, credential_file: Path | None
) -> providers.NewProvider:
    [provider] = providers.new_providers(
        {kind: kind.profile()[0]}, {kind: credential_file}
    )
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


def test_github_provider_is_created_from_the_token_file(tmp_path: Path) -> None:
    token = tmp_path / "token"
    token.write_text("ghp_secret\n")

    provider = read(GITHUB, token)

    assert provider.name == GITHUB.profile()[0]
    assert {k: v.get_secret_value() for k, v in provider.credentials.items()} == {
        "GITHUB_TOKEN": "ghp_secret"
    }


def test_nexus_provider_holds_the_username_and_password_as_two_credentials(
    tmp_path: Path,
) -> None:
    credentials = tmp_path / "nexus"
    credentials.write_text("will:pass:with:colons\n")

    provider = read(NEXUS, credentials)

    assert {k: v.get_secret_value() for k, v in provider.credentials.items()} == {
        "NEXUS_USERNAME": "will",
        "NEXUS_PASSWORD": "pass:with:colons",
    }


@pytest.mark.parametrize("text", ["will", "will:", ":pass"])
def test_nexus_credentials_without_username_and_password_are_refused(
    tmp_path: Path, text: str
) -> None:
    credentials = tmp_path / "nexus"
    credentials.write_text(text)

    with pytest.raises(
        ZepDevError, match="Nexus credential file .* must hold username:password"
    ):
        read(NEXUS, credentials)


def test_credential_file_is_read_from_stdin_for_dash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("ghp_stdin\n"))

    provider = read(GITHUB, Path("-"))

    assert provider.credentials["GITHUB_TOKEN"].get_secret_value() == "ghp_stdin"


def test_missing_credential_file_names_the_option_and_what_it_must_hold() -> None:
    with pytest.raises(
        ZepDevError, match="--github-token-file with a classic GitHub token"
    ):
        read(GITHUB, None)


def test_empty_credential_file_is_refused(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.write_text("\n")

    with pytest.raises(ZepDevError, match="Nexus credential file .* is empty"):
        read(NEXUS, empty)
