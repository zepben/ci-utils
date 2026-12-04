# Zep Dev

`zep-dev` creates local Kubernetes development Environments and provides chart utilities and repository operations for local and CI use.

- A **Template** ([example](examples/integration/template.yaml)) defines how the Environment is deployed and configured.
- A **Distribution** ([example](examples/integration/distribution.yaml)) selects the application charts.
- **Bindings** ([example](examples/bindings.yaml)) supply the machine-local paths and secret sources the Template needs.

## Examples

Set up the [Bindings](examples/bindings.yaml) on your machine:

```bash
mkdir -p ~/.config/zep-dev
cp zep-dev/examples/bindings.yaml ~/.config/zep-dev/bindings.yaml
```

Update the paths in the copied file, then create, inspect or destroy the Environment:

```sh
zep-dev environment create --template zep-dev/examples/integration/template.yaml
zep-dev environment list
zep-dev environment describe integration
zep-dev environment destroy integration
```

The example template publishes the map at http://127.0.0.1:8080. The describe command lists published endpoints under `addresses`.

## Development

| Area | Contracts and structure | Terms |
| --- | --- | --- |
| Development Environments | [Documentation](docs/development_environments/context.md) | [Terms](docs/development_environments/language.md) |
| CI | [Documentation](docs/ci/context.md) | [Terms](docs/ci/language.md) |

From the repository root, using Python 3.12 or later:

```sh
make check-zep-dev test-zep-dev
```
