# Agent Sandbox setup

## Host

Run `zep-dev sandbox`, Git, Podman and SSH on the **Host** (your Linux x86-64
workstation), not inside dev-env. Use the same account for the gateway, the
image build and VS Code. A gateway started inside dev-env has its own
registration. Finish and recover any work there before switching to the Host.

You need Landlock, Podman, read/write access to `/dev/kvm`, Git (2.48 or
newer for Worktrees), an SSH client and `zep-dev` on `PATH`. To use the
version in your checkout with [uv](https://docs.astral.sh/uv/concepts/tools/):

```sh
cd ~/git/ci-utils
uv tool install --editable ./zep-dev
zep-dev sandbox --help
```

Install `/etc/cdi/zepben-kvm.yaml` if missing:

```yaml
cdiVersion: "0.6.0"
kind: zepben.com/kvm
devices:
  - name: kvm
    containerEdits:
      deviceNodes:
        - path: /dev/kvm
```

## Sandbox image and gateway

Check that Podman can pass KVM to a container, then build the [Sandbox image](../../../sandbox-image/build.sh).
It contains development tools and the VM disk. The build needs neither AWS
credentials nor local Agent installations.

```sh
podman run --rm --device zepben.com/kvm=kvm docker.io/library/alpine:3 ls -l /dev/kvm
cd ~/git/ci-utils
./sandbox-image/build.sh
zep-dev sandbox list  # starts the OpenShell gateway on port 17680
```

The first `list` installs the pinned OpenShell binaries and registers the
`zep-dev` gateway. An empty list is normal. For direct OpenShell commands
in this guide, set this variable in your Host shell:

```sh
openshell="$HOME/.local/share/zep-dev/openshell/0.1.12/bin/openshell"
```

### Upgrading an existing installation

Rebuild the image for contract 3. Existing Sandboxes keep their original image.
The gateway reads its bind mount settings at startup. If you need to restart an
older gateway, wait until **all** Sandboxes are idle: restarting it can interrupt
their VMs. Identify the process on the Host:

```bash
pid=$(<"${XDG_STATE_HOME:-$HOME/.local/state}/zep-dev/openshell/gateway.pid")
ps -p "$pid" -o pid,args
```

Only if the command shows `openshell-gateway --name zep-dev --port 17680`, run
`kill -TERM "$pid"`. Once it exits, run `zep-dev sandbox list` to start the new
gateway. Existing Sandboxes keep their original image and selection.

## Agents and read-only Mounts

`zep-dev` reads `$XDG_CONFIG_HOME/zep-dev/sandboxes.yaml` (default
`~/.config/zep-dev/sandboxes.yaml`) on the Host at creation. The file and
both sections are optional. Keep only entries you have and want in **every**
new Sandbox.

```yaml
agents:
  claude: ~/.local/bin/claude
  opencode: ~/.opencode/bin/opencode
mounts:
  - ~/.gitconfig
  - ~/.inputrc
  - ~/scripts/bashrc:~/.bashrc.d/scripts.sh
```

### Agents

Select trusted, standalone Linux x86-64 executables.

Use absolute paths or `~/` paths to the executables themselves, not launchers
that depend on a Host installation. Each key is the command name in the Sandbox.
Every configured executable must be available at creation. `zep-dev` follows
symlinks and snapshots the files under the Sandbox's Host state directory.
If an upgrade changes an executable during the copy, creation fails and removes
the incomplete snapshots. Retry when the upgrade has finished. `zep-dev`
mounts just those copies read-only at `/opt/agents/bin`, after system tools on
`PATH`. The supplied LiteLLM profile permits all Agents there to use the gateway.

A Host upgrade, removal or configuration change affects only future Sandboxes.
Create a new Sandbox to pick up a new version. `destroy` removes the copies,
not the originals.

### Mounts

A Mount exposes a Host file or directory **read-only**, not a copy. The Agent
can read its contents. Check for credentials before sharing Git configuration
or scripts. Podman can relabel the source for shared SELinux access.

Write `OUTER[:INNER]`. In the file, use an absolute Host path or `~/...` for
`OUTER`. Without `INNER`, a path under your Host home appears at the same
relative path under `/home/dev`. Otherwise give a destination inside the
Sandbox home, where `~` means `/home/dev`. zep-dev follows source symlinks
but derives the default destination from the path you wrote.

Mounts cannot expose zep-dev state, cover each other or cover paths zep-dev
writes, such as `~/git`, `~/.config/containers`, `~/.npmrc` or
`~/.m2/settings.xml`. For a single Sandbox use [--mount](usage.md#select-repositories).

## SSH and VS Code

Put this at the **top** of the Host's `~/.ssh/config`, before any `Host` or
`Match` block. If you set `XDG_STATE_HOME`, substitute its absolute path for
`~/.local/state`.

```sshconfig
Include ~/.local/state/zep-dev/sandboxes/*/ssh_config
```

This one include serves Git, SSH and VS Code Remote-SSH. Replace any old
`host_ssh_config` include that routed connections through dev-env.
After creating a Sandbox, generate or refresh its entry from the Host:

```sh
zep-dev sandbox ssh-config hcs-auth
ssh openshell-hcs-auth.default
```

`ssh-config` writes the file and prints the same block. Use the alias on its
`Host` line in Remote-SSH. Set `remote.SSH.localServerDownload` to `always`
in local VS Code settings so the Host downloads the server. No per-Sandbox
key copying or proxy edits are needed.

## GitHub and Nexus

`zep-dev sandbox create` reads credentials only for providers missing from the gateway.
It reports the environment variable names or file it used, never the values.

| Provider | Environment (first choice) | Otherwise |
| --- | --- | --- |
| GitHub | `GITHUB_TOKEN` | The password from the `ghcr.io` login in Podman or Docker |
| Nexus | `NEXUS_USERNAME` and `NEXUS_PASSWORD` | The `zepben-maven` server in `~/.m2/settings.xml` |

**GitHub:** Use a classic token with `repo` and `read:packages`, **not** `write:packages`.
A registry login alone does not establish those permissions. zep-dev does not check scopes.
If your registry token can publish packages or cannot read private repositories, set
`GITHUB_TOKEN` to a suitable token before creating the provider.

zep-dev looks for `ghcr.io` in `$XDG_RUNTIME_DIR/containers/auth.json` (when set),
`~/.config/containers/auth.json`, then `~/.docker/config.json`. The first matching
entry must contain inline `auth`. If you use a credential helper, set `GITHUB_TOKEN`.

**Nexus:** Set both variables or neither. Maven's `username` and `password` can be
plain text or a single `${env.NAME}` reference. For encrypted passwords or other
expressions, set both variables directly.

Each Sandbox gets GitHub, Nexus and all providers on the gateway whose names
do not start with `zep-dev-`. The repository selection limits the initial
checkouts, not provider access.

Destroying a Sandbox does not remove its providers. To replace a credential, first retire
Sandboxes using that shared provider. Using the [OpenShell CLI](#sandbox-image-and-gateway), run
`"$openshell" -g zep-dev provider list`, then
`"$openshell" -g zep-dev provider delete NAME` for the affected provider only. The next
`zep-dev sandbox create` reads the replacement credential.

## LiteLLM

For Neara, use harness on the Host to register the provider. Neither the Sandbox
nor the image build runs harness. With `harness`, `jq` and Python 3 on the Host,
use Bash and the [OpenShell CLI](#sandbox-image-and-gateway) before creation:

```bash
"$openshell" -g zep-dev provider list
```

If `neara-litellm` is already registered, skip the login block. See
[updating the profile](#updating-the-profile) when upgrading from contract 2.
Otherwise register an offline harness session in the same shell:

```bash
(
  set +x
  set -euo pipefail
  os() { "$openshell" -g zep-dev "$@"; }
  # Skip this import if the profile exists but the provider does not.
  os provider profile import --global -f ~/git/ci-utils/sandbox-image/neara-litellm.yaml
  login=$(harness login --offline --export)
  client=$(jq -er '.client_id' <<<"$login")
  NEARA_HARNESS_API_KEY=$(jq -er '.token.access_token' <<<"$login")
  REFRESH_TOKEN=$(jq -er '.token.refresh_token' <<<"$login")
  expiry_ms=$(python3 -I -c '
import base64, json, sys
payload = sys.stdin.read().split(".")[1]
print(int(json.loads(base64.urlsafe_b64decode(payload + "==="))["exp"]) * 1000)
' <<<"$NEARA_HARNESS_API_KEY")
  export NEARA_HARNESS_API_KEY REFRESH_TOKEN
  os provider create --name neara-litellm --type neara-litellm \
    --credential NEARA_HARNESS_API_KEY
  os provider refresh configure neara-litellm \
    --credential-key NEARA_HARNESS_API_KEY --strategy oauth2-refresh-token \
    --material client_id="$client" --secret-material-env refresh_token=REFRESH_TOKEN \
    --credential-expires-at "$expiry_ms"
  os provider refresh rotate neara-litellm --credential-key NEARA_HARNESS_API_KEY
  os provider refresh status neara-litellm --credential-key NEARA_HARNESS_API_KEY
)
```

### Updating the profile

Rebuilding the image does not change an imported OpenShell profile. The old
`/opt/agents/**` rule also matches the new snapshots. The [current profile](../../../sandbox-image/neara-litellm.yaml)
limits access to `/opt/agents/bin/*`. Wait until no Sandbox needs the old
harness interpreter or versioned executable paths: a global update can affect
attached Sandboxes at their next provider sync.

On the Host, export the registered profile and edit **only** its `binaries`
entry. Keep its `id` and `resource_version`; the repository file does not
contain the gateway's revision. Review the change before applying it. Use
`update`, not `import` or `lint`: OpenShell 0.1.12 checks for an unused ID
when linting a new global profile.

```bash
profile=$(mktemp --suffix=.yaml)
"$openshell" -g zep-dev provider profile export --global neara-litellm > "$profile"
vi "$profile"  # change /opt/agents/** to /opt/agents/bin/*
"$openshell" -g zep-dev provider profile update --global neara-litellm -f "$profile"
```

### Claude Code in VS Code

The extension normally runs its own executable. To use the snapshot instead,
set `claudeCode.claudeProcessWrapper` in the remote machine settings to the
absolute path of an executable script like this one in the Sandbox. Use the
extension panel (`claudeCode.useTerminal: false`) and set `claudeCode.disableLoginPrompt`
to `true` for the gateway login. This minimal wrapper omits the explicit test model
and update and telemetry switches used in the VS Code experiment:

```sh
#!/bin/sh
set -eu
# The extension passes its bundled executable before the arguments.
case ${1-} in /*/claude|/*/claude.exe) shift;; esac
export ANTHROPIC_BASE_URL=https://litellm.int.neara.dev
export ANTHROPIC_AUTH_TOKEN="${NEARA_HARNESS_API_KEY:?missing OpenShell provider}"
export CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY=1
exec /opt/agents/bin/claude "$@"
```

The variable contains OpenShell's placeholder. Do not put an access token in the
script. The previous image's `claude-via-proxy` wrapper is no longer present.

[Start a Sandbox](usage.md)
