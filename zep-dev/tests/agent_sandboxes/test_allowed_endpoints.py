from tests.support.openshell import FakeOpenShell
from zep_dev.agent_sandboxes import allowed_endpoints
from zep_dev.agent_sandboxes.allowed_endpoints import PROFILE
from zep_dev.agent_sandboxes.openshell import OpenShellSandbox
from zep_dev.agent_sandboxes.sandbox_policy import READ_ONLY
from zep_dev.agent_sandboxes.spec import AllowedEndpoint

FOO = AllowedEndpoint("foo.example", 443)
BAR = AllowedEndpoint("bar.example", 8443)
WRITES = {"import-profile", "update-profile", "delete-profile", "attach", "detach"}


def running(fake: FakeOpenShell, *names: str) -> None:
    for name in names:
        fake.sandboxes[name] = OpenShellSandbox(name=name, phase="Ready")
        fake.attached[name] = {"zep-dev-github-1234abcd"}


def test_the_first_allowed_endpoint_reaches_every_running_sandbox(
    fake_openshell: FakeOpenShell,
) -> None:
    running(fake_openshell, "hcs", "ewb")

    allowed_endpoints.change(fake_openshell.gateway, add=[FOO])

    assert fake_openshell.profiles[PROFILE] == (1, [("foo.example", 443)])
    assert PROFILE in fake_openshell.providers
    assert fake_openshell.credentials[PROFILE] == {}
    assert all(PROFILE in fake_openshell.attached[n] for n in ("hcs", "ewb"))


def test_allowed_endpoints_are_read_only_like_the_sandbox_policy() -> None:
    document = allowed_endpoints.profile({FOO})

    assert document["endpoints"] == [{"host": "foo.example", "port": 443, **READ_ONLY}]


def test_a_change_rebuilds_the_profile_from_the_exported_version(
    fake_openshell: FakeOpenShell,
) -> None:
    running(fake_openshell, "hcs")
    allowed_endpoints.change(fake_openshell.gateway, add=[FOO])

    before = allowed_endpoints.change(fake_openshell.gateway, add=[BAR])

    assert before == {FOO}
    assert fake_openshell.profiles[PROFILE] == (
        2,
        [("bar.example", 8443), ("foo.example", 443)],
    )


def test_allowing_a_listed_endpoint_changes_nothing(
    fake_openshell: FakeOpenShell,
) -> None:
    running(fake_openshell, "hcs")
    allowed_endpoints.change(fake_openshell.gateway, add=[FOO])
    fake_openshell.events.clear()

    assert allowed_endpoints.change(fake_openshell.gateway, add=[FOO]) == {FOO}

    assert WRITES.isdisjoint(fake_openshell.operations())


def test_removing_an_unlisted_endpoint_changes_nothing(
    fake_openshell: FakeOpenShell,
) -> None:
    running(fake_openshell, "hcs")

    assert allowed_endpoints.change(fake_openshell.gateway, drop=[FOO]) == set()

    assert WRITES.isdisjoint(fake_openshell.operations())
    assert fake_openshell.profiles == {}


def test_removing_the_last_endpoint_leaves_no_provider_on_any_sandbox(
    fake_openshell: FakeOpenShell,
) -> None:
    running(fake_openshell, "hcs", "ewb")
    allowed_endpoints.change(fake_openshell.gateway, add=[FOO])

    allowed_endpoints.change(fake_openshell.gateway, drop=[FOO])

    assert fake_openshell.profiles == {}
    assert PROFILE not in fake_openshell.providers
    assert all(PROFILE not in a for a in fake_openshell.attached.values())


def test_a_change_attaches_sandboxes_an_earlier_change_missed(
    fake_openshell: FakeOpenShell,
) -> None:
    running(fake_openshell, "hcs")
    allowed_endpoints.change(fake_openshell.gateway, add=[FOO])
    running(fake_openshell, "ewb")

    allowed_endpoints.change(fake_openshell.gateway, add=[FOO])

    assert PROFILE in fake_openshell.attached["ewb"]


def test_listing_reads_the_profile_without_changing_anything(
    fake_openshell: FakeOpenShell,
) -> None:
    assert allowed_endpoints.listed(fake_openshell.gateway) == set()
    fake_openshell.profiles[PROFILE] = (3, [("foo.example", 443)])

    assert allowed_endpoints.listed(fake_openshell.gateway) == {FOO}
    assert fake_openshell.operations() == []
