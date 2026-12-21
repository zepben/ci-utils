"""Allowed endpoints: what every Sandbox may read beyond the Sandbox policy.

zep-dev's OpenShell gateway keeps them in one credential-free provider profile, whose provider is
attached to every Sandbox, so a change reaches running Sandboxes without recreating them. The
gateway checks each change against every attached Sandbox and refuses a conflicting one.

A recreated gateway loses them: lasting endpoints belong in policy.yaml.
"""

import json
from collections.abc import Iterable, Set

from zep_dev.agent_sandboxes import openshell
from zep_dev.agent_sandboxes.openshell import Gateway
from zep_dev.agent_sandboxes.sandbox_policy import READ_ONLY
from zep_dev.agent_sandboxes.spec import AllowedEndpoint

# Also the provider's name. Not named by a hash like zep-dev's other profiles: its content changes
# in place, and the gateway keeps the one copy of the list.
PROFILE = "zep-dev-allowed-endpoints"


def listed(gateway: Gateway) -> set[AllowedEndpoint]:
    return _current(gateway)[0]


def change(
    gateway: Gateway,
    *,
    add: Iterable[AllowedEndpoint] = (),
    drop: Iterable[AllowedEndpoint] = (),
) -> set[AllowedEndpoint]:
    """Change the list for every Sandbox, and return the list as it was.

    Allowing a listed endpoint or dropping an unlisted one changes nothing. With none left, the
    provider and its profile are removed: an empty profile would give each Sandbox a network rule
    without endpoints, which OpenShell's supervisor has not been shown to accept.
    """
    current, version = _current(gateway)
    updated = (current | set(add)) - set(drop)
    if not updated:
        _remove(gateway, profile_exists=version is not None)
        return current
    if updated != current:
        document = json.dumps(profile(updated, version))
        if version is None:
            openshell.import_profile(gateway, document)
        else:
            openshell.update_profile(gateway, PROFILE, document)
    # Even when nothing changed: completes an earlier change that failed part way.
    _attach_everywhere(gateway)
    return current


def profile(
    endpoints: Set[AllowedEndpoint], resource_version: int | None = None
) -> dict[str, object]:
    """The whole profile, from the allowed endpoints alone."""
    return {
        "id": PROFILE,
        **(
            {"resource_version": resource_version}
            if resource_version is not None
            else {}
        ),
        "display_name": "Allowed endpoints",
        "description": "Endpoints every Sandbox may read, beyond the Sandbox policy",
        "category": "other",
        "endpoints": [
            {"host": endpoint.host, "port": endpoint.port, **READ_ONLY}
            for endpoint in sorted(endpoints)
        ],
        "binaries": ["/**"],
    }


def _current(gateway: Gateway) -> tuple[set[AllowedEndpoint], int | None]:
    """The listed endpoints and the profile's resource version, None if it does not exist."""
    if PROFILE not in openshell.profile_ids(gateway):
        return set(), None
    exported = openshell.export_profile(gateway, PROFILE)
    endpoints = {AllowedEndpoint(e.host, e.port) for e in exported.endpoints}
    return endpoints, exported.resource_version


def _attach_everywhere(gateway: Gateway) -> None:
    if PROFILE not in openshell.provider_names(gateway):
        openshell.create_provider(gateway, PROFILE, {})
    for sandbox in openshell.list_sandboxes(gateway):
        if PROFILE not in openshell.sandbox_providers(gateway, sandbox.name):
            openshell.attach_provider(gateway, sandbox.name, PROFILE)


def _remove(gateway: Gateway, *, profile_exists: bool) -> None:
    if PROFILE in openshell.provider_names(gateway):
        for sandbox in openshell.list_sandboxes(gateway):
            if PROFILE in openshell.sandbox_providers(gateway, sandbox.name):
                openshell.detach_provider(gateway, sandbox.name, PROFILE)
        openshell.delete_provider(gateway, PROFILE)
    if profile_exists:
        openshell.delete_profile(gateway, PROFILE)
