#!/usr/bin/env bash
# Builds the Sandbox image, localhost/zep-dev-sandbox:<contract>, with this machine's Podman.
# Needs an AWS SSO session for CodeArtifact (aws sso login --profile internal-tooling): the token
# reaches the build only as a build secret. The Agents are the ones installed in this HOME:
# Claude Code, opencode and harness's model descriptor are copied, and harness is installed at
# this HOME's version, so the descriptor matches it.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
# The image's tag is its contract with zep-dev, so zep-dev's default names the image it can run.
contract=$(sed -n 's/^LABEL com\.zepben\.zep-dev\.sandbox-image=//p' "$here/Containerfile")
image=localhost/zep-dev-sandbox:$contract
claude_version=$(basename "$(readlink -f "$HOME/.local/bin/claude")")
harness_version=$(sed -n 's/^requirements = .*name = "neara-harness", specifier = "==\([^"]*\)".*/\1/p' \
  "$HOME/.local/share/uv/tools/neara-harness/uv-receipt.toml")
secret=$(mktemp)
trap 'rm -f "$secret"' EXIT
aws codeartifact get-authorization-token --domain neara --domain-owner 990076973628 \
  --region ap-southeast-2 --profile internal-tooling --query authorizationToken --output text > "$secret"
podman build -t "$image" \
  --build-arg CLAUDE_VERSION="$claude_version" \
  --build-arg HARNESS_VERSION="$harness_version" \
  --secret id=codeartifact,src="$secret" \
  --build-context claude="$HOME/.local/share/claude/versions" \
  --build-context opencode="$HOME/.opencode/bin" \
  --build-context harness-cache="$HOME/.cache/neara-harness" \
  "$here"
# The superseded image lost its tag; it stays while a Sandbox uses it. Filtered by the label,
# because an unfiltered prune would remove every untagged image on this machine.
podman image prune -f --filter label=com.zepben.zep-dev.sandbox-image >/dev/null
podman image inspect "$image" --format "built $image {{.Id}}"
