This repo contains useful tools used in CI workflows at Zepben.

# Zep Dev

Local Kind cluster tooling used for development as well as shared helm repos. See [README](zep-dev/README.md).

# Pipelines

Creating container and virtual machine images using Packer.

#### Tools needed
1. [Packer](https://www.packer.io/downloads.html)
2. [Docker](https://www.docker.com/) (When building docker images)

#### Building Docker image

1. Login to the registry `docker login`.

2. Cd into a directory.

3. Execute `packer build config.json` command.
