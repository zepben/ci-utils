from pathlib import Path

import yaml

from tests.support.openshell import IMAGE
from zep_dev.agent_sandboxes import sandbox_policy
from zep_dev.agent_sandboxes.providers import PROVIDER_KINDS
from zep_dev.agent_sandboxes.resources import resource
from zep_dev.agent_sandboxes.spec import SandboxSpec, sandbox_name

SPEC = SandboxSpec(
    name=sandbox_name("hcs"),
    checkouts=(Path("/home/u/git/hcs"), Path("/srv/ewb")),
    image=IMAGE,
)


def read_write() -> list[str]:
    policy = yaml.safe_load(sandbox_policy.render(SPEC))
    return list(policy["filesystem_policy"]["read_write"])


def read_only(*checkouts: str) -> list[str]:
    spec = SandboxSpec(
        name=sandbox_name("hcs"), checkouts=tuple(map(Path, checkouts)), image=IMAGE
    )
    policy = yaml.safe_load(sandbox_policy.render(spec))
    return list(policy["filesystem_policy"]["read_only"])


def test_sandbox_policy_lets_the_vm_use_its_runtime_and_memory_directories() -> None:
    assert "/run/user/1000" in read_write()
    assert "/var/lib/zep-dev/vm-memory" in read_write()
    assert "/dev/kvm" in read_write()


def test_sandbox_policy_makes_each_checkout_writable_wherever_it_is() -> None:
    assert {"/home/u/git/hcs", "/srv/ewb"} <= set(read_write())


def test_sandbox_policy_makes_the_checkouts_root_listable() -> None:
    assert "/home/u/git" in read_only("/home/u/git/hcs", "/home/u/git/ewb")


def test_sandbox_policy_adds_nothing_listable_for_a_sole_checkout() -> None:
    packaged = yaml.safe_load(resource("policy.yaml").read_text())
    assert read_only("/home/u/git/hcs") == packaged["filesystem_policy"]["read_only"]


def test_sandbox_policy_never_makes_the_filesystem_root_readable() -> None:
    assert "/" not in read_only("/home/u/git/hcs", "/srv/ewb")
    assert "/home/u/git/hcs" not in read_only("/home/u/git/hcs", "/srv/ewb")


def test_sandbox_policy_refuses_to_run_without_landlock() -> None:
    policy = yaml.safe_load(sandbox_policy.render(SPEC))
    assert policy["landlock"] == {"compatibility": "hard_requirement"}


def test_hosts_given_a_credential_are_only_in_their_provider_profiles() -> None:
    """The policy relays its hosts without TLS termination, where no placeholder can be replaced."""
    policy = yaml.safe_load(sandbox_policy.render(SPEC))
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
