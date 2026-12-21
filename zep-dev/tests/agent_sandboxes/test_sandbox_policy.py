import yaml

from zep_dev.agent_sandboxes import sandbox_policy
from zep_dev.agent_sandboxes.providers import PROVIDER_KINDS
from zep_dev.agent_sandboxes.resources import resource


def read_write() -> list[str]:
    policy = yaml.safe_load(sandbox_policy.render())
    return list(policy["filesystem_policy"]["read_write"])


def test_sandbox_policy_lets_the_vm_use_its_runtime_and_memory_directories() -> None:
    assert "/run/user/1000" in read_write()
    assert "/var/lib/zep-dev/vm-memory" in read_write()
    assert "/dev/kvm" in read_write()


def test_sandbox_policy_refuses_to_run_without_landlock() -> None:
    policy = yaml.safe_load(sandbox_policy.render())
    assert policy["landlock"] == {"compatibility": "hard_requirement"}


def test_hosts_given_a_credential_are_only_in_their_provider_profiles() -> None:
    """A policy endpoint has no access rules; listing a profile's host there too would give it
    a second rule without the profile's read-only rules.
    """
    policy = yaml.safe_load(sandbox_policy.render())
    relayed = {
        endpoint["host"]
        for rule in policy["network_policies"].values()
        for endpoint in rule["endpoints"]
    }
    credentialed = {
        endpoint["host"]
        for kind in PROVIDER_KINDS
        for endpoint in yaml.safe_load(
            resource(f"{kind.name}-provider-profile.yaml").read_text()
        )["endpoints"]
    }
    assert relayed & credentialed == set()


def test_sandbox_policy_terminates_tls_for_every_host() -> None:
    """A relayed TLS connection is checked only by its address, so through one CDN address it
    could reach any site that CDN serves.
    """
    policy = yaml.safe_load(sandbox_policy.render())
    endpoints = [
        endpoint
        for rule in policy["network_policies"].values()
        for endpoint in rule["endpoints"]
    ]
    assert endpoints
    for endpoint in endpoints:
        assert "tls" not in endpoint, endpoint["host"]
        assert endpoint.get("protocol") != "tcp", endpoint["host"]
