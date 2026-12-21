#!/usr/bin/env bash
# Builds the Sandbox image, localhost/zep-dev-sandbox:<contract>, with this machine's Podman.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
# The image's tag is its contract with zep-dev, so zep-dev's default names the image it can run.
contract=$(sed -n 's/^LABEL com\.zepben\.zep-dev\.sandbox-image=//p' "$here/Containerfile")
image=localhost/zep-dev-sandbox:$contract
podman build -t "$image" "$here"
podman image inspect "$image" --format "built $image {{.Id}}"
