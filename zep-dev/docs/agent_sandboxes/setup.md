# Agent Sandbox setup

## Host

Linux x86-64, Landlock, Podman, read/write access to `/dev/kvm`.
On the Podman host, install `/etc/cdi/zepben-kvm.yaml` if missing:

```yaml
cdiVersion: "0.6.0"
kind: zepben.com/kvm
devices:
  - name: kvm
    containerEdits:
      deviceNodes:
        - path: /dev/kvm
```

## dev-env

The [image build](../../../sandbox-image/build.sh) needs Claude Code, opencode and `neara-harness` (uv) installed locally.

```sh
podman run --rm --device zepben.com/kvm=kvm docker.io/library/alpine:3 ls -l /dev/kvm
cd ~/git/ci-utils
aws sso login --profile internal-tooling
harness sync
./sandbox-image/build.sh
zep-dev sandbox list  # starts the OpenShell gateway on port 17680
```

When upgrading from the clone-only version, rebuild the image for contract 2.
The gateway reads its bind mount settings at startup. If the old gateway is
running, wait until all Sandboxes are idle: restarting it can interrupt their VMs.
Identify the process in dev-env:

```bash
pid=$(<"${XDG_STATE_HOME:-$HOME/.local/state}/zep-dev/openshell/gateway.pid")
ps -p "$pid" -o pid,args
```

Only if the command shows `openshell-gateway --name zep-dev --port 17680`, run
`kill -TERM "$pid"`. Once it exits, run `zep-dev sandbox list` to start the new
gateway. Existing Sandboxes keep their original image and selection.

For Git and VS Code, put this **before any Host block** in `~/.ssh/config`.
If you set `XDG_STATE_HOME`, substitute its absolute path for `~/.local/state`.

```sshconfig
Include ~/.local/state/zep-dev/sandboxes/*/ssh_config
```

VS Code remote setting: `claudeCode.claudeProcessWrapper` = `/opt/agents/bin/claude-via-proxy`.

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

zep-dev no longer reads `~/.config/zep-dev/credentials/`.

Each Sandbox gets GitHub, Nexus and all non-`zep-dev-` providers on the gateway. The repository selection limits the initial checkouts, not provider access.

Destroying a Sandbox does not remove its providers. To replace a credential, first retire
Sandboxes using that shared provider. Run `openshell -g zep-dev provider list`, then
`openshell -g zep-dev provider delete NAME` for the affected provider only. The next
`zep-dev sandbox create` reads the replacement credential.

## LiteLLM

In Bash, before creating the first Sandbox:

```bash
openshell="$HOME/.local/share/zep-dev/openshell/0.1.12/bin/openshell"
"$openshell" -g zep-dev provider list
```

If `neara-litellm` is missing, run this in the same shell to register an offline harness session:

```bash
(
  set +x
  set -euo pipefail
  os() { "$openshell" -g zep-dev "$@"; }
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

[Start a Sandbox](usage.md)
