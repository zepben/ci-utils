from collections.abc import Sequence
from pathlib import Path

import yaml

from zep_dev.agent_sandboxes import sandbox_policy
from zep_dev.agent_sandboxes.providers import PROVIDER_KINDS
from zep_dev.agent_sandboxes.resources import resource
from zep_dev.agent_sandboxes.spec import Bind

READ_ONLY = {"protocol": "rest", "access": "read-only", "enforcement": "enforce"}


def read_write(binds: Sequence[Bind] = ()) -> list[str]:
    policy = yaml.safe_load(sandbox_policy.render(binds))
    return list(policy["filesystem_policy"]["read_write"])


def test_sandbox_policy_lets_the_vm_use_its_runtime_and_memory_directories() -> None:
    assert "/run/user/1000" in read_write()
    assert "/var/lib/zep-dev/vm-memory" in read_write()
    assert "/dev/kvm" in read_write()


def test_each_bind_is_writable_at_its_host_path() -> None:
    assert "/home/u/git/hcs" in read_write([Bind(Path("/home/u/git/hcs"))])


def test_sandbox_policy_refuses_to_run_without_landlock() -> None:
    policy = yaml.safe_load(sandbox_policy.render())
    assert policy["landlock"] == {"compatibility": "hard_requirement"}


def test_hosts_given_a_credential_are_only_in_their_provider_profiles() -> None:
    """Each such host's access is stated once, in the profile that carries its credential."""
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


def test_sandbox_policy_only_lets_the_sandbox_read_from_its_hosts() -> None:
    """Inspected, so a CDN address reaches only its own host, and read-only, so nothing can be
    pushed or uploaded there with an account of the Agent's own.
    """
    policy = yaml.safe_load(sandbox_policy.render())
    endpoints = [
        endpoint
        for rule in policy["network_policies"].values()
        for endpoint in rule["endpoints"]
    ]
    assert endpoints
    for endpoint in endpoints:
        assert endpoint == endpoint | READ_ONLY, endpoint["host"]
        assert "tls" not in endpoint, endpoint["host"]
