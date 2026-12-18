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

For Git and VS Code, put this **before any Host block** in `~/.ssh/config`.
If you set `XDG_STATE_HOME`, substitute its absolute path for `~/.local/state`.

```sshconfig
Include ~/.local/state/zep-dev/sandboxes/*/ssh_config
```

VS Code remote setting: `claudeCode.claudeProcessWrapper` = `/opt/agents/bin/claude-via-proxy`.

## GitHub and Nexus

For the first `create`, point these at private files outside your repositories:

```sh
# Classic token: repo and read:packages, NOT write:packages
export ZEP_DEV_GITHUB_TOKEN_FILE="$HOME/.config/zep-dev/credentials/github-token"
# username:password
export ZEP_DEV_NEXUS_CREDENTIALS_FILE="$HOME/.config/zep-dev/credentials/nexus"
```

Existing providers ignore these files. Each Sandbox gets GitHub, Nexus and all non-`zep-dev-` providers on the gateway. Linking limits the initial checkout, not provider access.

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
