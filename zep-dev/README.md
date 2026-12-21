# Zep Dev

`zep-dev` creates local Kubernetes development Environments and [Agent Sandboxes](docs/agent_sandboxes/usage.md) and provides chart utilities and repository operations for local and CI use.

- A **Template** ([example](examples/integration/template.yaml)) defines how the Environment is deployed and configured.
- A **Distribution** selects the application charts, if the Template uses any.
- **Bindings** ([example](examples/bindings.yaml)) supply the machine-local paths and secret sources the Template needs.

## Examples

The example runs PostgreSQL using the public CloudNativePG chart.

Create, inspect or destroy the Environment:

```sh
zep-dev environment create --template zep-dev/examples/integration/template.yaml
zep-dev environment list
zep-dev environment describe zep-dev-smoke
zep-dev environment destroy zep-dev-smoke
```

`environment describe` reports the PostgreSQL endpoint under `addresses.zep-dev-smoke.postgres.postgresql`. Kind picks a free host port on `127.0.0.1`.

## Tools

`zep-dev tools install` downloads the pinned Helm, ct, Kind, kubectl, Terraform and other tools and installs them in `${XDG_CACHE_HOME:-~/.cache}/zep-dev/tools/bin`.

To use the tools from your shell, add this line to `~/.bashrc`:

```sh
export PATH="${XDG_CACHE_HOME:-$HOME/.cache}/zep-dev/tools/bin:$PATH"
```

To use zep-dev outside a project virtualenv, install it with [uv](https://docs.astral.sh/uv/concepts/tools/):

```sh
uv tool install 'zep-dev @ git+https://github.com/zepben/ci-utils.git@main#subdirectory=zep-dev'
```

## Agent Sandboxes

A Sandbox gives an Agent a VM for Podman and Kind. Use `--clone` for independent Git state, `--worktree` for a separate checkout on a shared branch database, or `--bind` for direct Host edits.
See [setup, Git workflow and cleanup](docs/agent_sandboxes/usage.md) before the first run.

## Shell completion

For Bash, generate the completion script once:

```bash
_ZEP_DEV_COMPLETE=bash_source zep-dev > ~/.zep-dev-complete.bash
```

Add `source ~/.zep-dev-complete.bash` to `~/.bashrc` and start a new shell.
For other shells, see [Click's setup instructions](https://click.palletsprojects.com/en/stable/shell-completion/#enabling-completion).

Try `zep-dev sandbox shell hc<Tab>` or `zep-dev images list --environment <Tab>`.
Completion suggests names from local operational directories without contacting
OpenShell or Kind. The names can differ from `sandbox list` and `environment list`.

## Development

| Area | Contracts and structure | Terms |
| --- | --- | --- |
| Development Environments | [Documentation](docs/development_environments/context.md) | [Terms](docs/development_environments/language.md) |
| Agent Sandboxes | [Documentation](docs/agent_sandboxes/context.md) | [Terms](docs/agent_sandboxes/language.md) |
| CI | [Documentation](docs/ci/context.md) | [Terms](docs/ci/language.md) |

From the repository root, using Python 3.12 or later:

```sh
make check-zep-dev test-zep-dev
```

`make integration-test` creates or reuses the example Environment and runs the tests marked `integration`. The Python test connects to the `input` database at the described address and checks that `app_owner` owns both `app` and `input`. The Environment stays running locally; `make destroy-environment` removes it.

## Clanker Experiment

The tool uses a small subset of [Domain-Driven Design](https://en.wikipedia.org/wiki/Domain-driven_design) as an experiment in LLM-assisted development. Each bounded context defines its own language, rules and code ownership. The aim is to make changes easier to place and architectural mistakes easier to detect.

| Context | Responsibility | Documentation |
| --- | --- | --- |
| Development Environments | Create, reuse, inspect and destroy named local Kubernetes Environments. | [Context](docs/development_environments/context.md), [language](docs/development_environments/language.md) |
| Agent Sandboxes | Give Agents independent repositories and a private development VM. | [Context](docs/agent_sandboxes/context.md), [language](docs/agent_sandboxes/language.md) |
| CI | Reusable repository checks and maintenance operations, callable locally or by CI. | [Context](docs/ci/context.md), [language](docs/ci/language.md) |

Use the relevant context's terms in code, tests, errors and documentation. Tests enforce the dependency boundaries. Existing chart and tool utilities remain outside these contexts, with shared contracts available to their consumers.
