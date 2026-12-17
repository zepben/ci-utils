# Bounded context: Agent Sandboxes

Ubiquitous language: [language.md](language.md).
Code: `src/zep_dev/agent_sandboxes/`.
Tests: `tests/agent_sandboxes/`.

## Purpose

Let an Agent edit a Developer's Checkouts, build images and run Kind clusters,
while it cannot commit, push, reach hosts the Sandbox policy does not allow, or
read credentials other than Grant files and OpenShell provider placeholders. The
Developer creates, lists, describes, enters and destroys named Sandboxes from
dev-env.

Not in scope: Environments and Kind clusters inside the VM (Agents create them
with zep-dev, unchanged); installing or configuring Agents (the Base image does
that); Agent OpenShell providers such as LiteLLM's (the Developer creates them);
the host's CDI spec for KVM (needs root).

## Context map and external relationships

Upstream and downstream describe contract direction, as in the
[Development Environments context map](../development_environments/context.md#context-map-and-external-relationships).

| Context, dependency or consumer | Direction | Relationship |
| --- | --- | --- |
| OpenShell v0.1.12: CLI, gateway, Podman driver, supervisor | Upstream | We conform to its CLI, its JSON and YAML formats and its terms, at one pinned version. `openshell.py` and `openshell_gateway.py` translate between the Sandbox model and OpenShell. |
| Podman, podman machine, QEMU, KVM, gvproxy, virtiofsd | Upstream | Used inside the Sandbox by the Sandbox layer and the VM keeper. |
| Base image (the Developer's, such as dev-env's) | Upstream | The Sandbox layer requires `dnf` and a user with the Developer's uid. |
| GitHub | Upstream | Reached through zep-dev's GitHub OpenShell provider profile, which allows reads only. |
| Agents, harness | Downstream | Run inside a Sandbox and rely on its environment: `CONTAINER_HOST` for the VM's Podman, `KIND_EXPERIMENTAL_PROVIDER=podman`. |
| The Developer's SSH client, VS Code Remote-SSH | Downstream | Consume the `ssh-config` block. |
| [Development Environments](../development_environments/context.md) | Separate bounded context | Neither context imports the other. Agents create Environments inside a Sandbox; this context never creates or reads one. |
| [CI](../ci/context.md) | Separate bounded context | No relationship. |
| Tool installation (`infrastructure/tool_installation.py`) | Shared infrastructure | Installs the pinned OpenShell binaries and checks their hashes. |

## Rules

Behaviour that must survive a change. Rules about field validity are not repeated
here: read `spec.sandbox_name`, `spec.CheckoutPath` and `spec.VmMemory`.

**Sandbox image and Sandbox layer** (tests: `test_sandbox_image.py`,
`test_vm_keeper.py`)

- The Sandbox image is built `FROM` the Base image's ID, not its name, and its tag
  `localhost/zep-dev-sandbox:<hash>` is the hash of the rendered build context. A
  new Base image or a change to any Sandbox layer file gives a new tag; an existing
  tag is never rebuilt (`SandboxImage.from_files`, `sandbox_image.build_if_absent`).
- The Base image must have `dnf` and a user with the Developer's uid. The Sandbox
  layer's build fails with a message naming the missing requirement (checked by
  building, not by a unit test).
- The Sandbox layer bakes in the VM disk, the qemu x86_64 disk of
  `quay.io/podman/machine-os:5.8`, pinned by `sandbox_image.VM_DISK_DIGEST` and
  checked by the build; the VM keeper initialises the VM from it, so a new Sandbox
  downloads no VM disk. Move the pin to a new Podman minor version only once
  Fedora ships it: a Podman newer than the VM is Podman's normal state after an
  upgrade, one older is not.
- Git over HTTPS to github.com uses a credential helper the Sandbox layer installs
  in the system Git config, which sends `GITHUB_TOKEN`, the GitHub OpenShell
  provider's placeholder. The Base image's `/etc/gitconfig` is kept.
- Every name and path shared between zep-dev, the Sandbox layer and the VM keeper
  comes from `spec.py`: `SandboxLayout` and the `VM_MACHINE`, `VM_MEMORY_DIR` and
  `VM_DISK` constants. The scripts read them from the Sandbox image's
  environment; they read no `ZEP_DEV_*` variable that `SandboxSpec.environment()` or
  `SandboxLayout.image_environment()` does not set.
- The VM keeper is the OpenShell sandbox's main process. It initialises the VM from
  the baked disk only when it does not exist, shares each Checkout and `~/.config/containers` with it,
  and on every start starts the VM, bounds the guest's writeback and starts the
  Kind nodes. A failure is written to the VM status and the VM keeper stays up, so
  the Sandbox can be inspected. On TERM it syncs the guest, as a best effort.

**Sandbox policy** (tests: `test_sandbox_policy.py`)

- Every Sandbox gets the packaged policy, with the Developer's runtime directory and
  the VM memory directory added by a structured edit (`sandbox_policy.render`).
- Landlock is a hard requirement: if the filesystem section cannot be applied, the
  OpenShell sandbox fails to start rather than running with it partly applied
  (OpenShell v0.1.12, how-it-works/policies/schema).

**OpenShell gateway** (tests: `test_openshell_gateway.py`, `test_openshell.py`)

- zep-dev has its own OpenShell gateway, `zep-dev` on `https://127.0.0.1:17680`, at
  one pinned OpenShell version (`openshell.VERSION`). Every command first runs
  `openshell_gateway.ensure_running()`, which installs the pinned binaries with
  checked hashes, and configures, registers and starts the gateway if nothing answers
  on its port. The gateway is started in a session of its own and outlives the
  command.
- A running OpenShell gateway of another version is refused, with the pid zep-dev
  recorded when it started it, if that process still runs.
- Every `openshell` command is built by `Gateway.command()`: the pinned binary, then
  `-g zep-dev`. `Gateway` is returned only by `ensure_running()`, so no call can reach
  another OpenShell gateway.
- The gateway runs with a fixed environment (`gateway_environment`): the caller's
  `OPENSHELL_*` and XDG settings never reach it. Its certificates are generated in
  that environment, because `generate-certs` also registers a CLI gateway named
  `openshell` in `$XDG_CONFIG_HOME`.

**GitHub OpenShell provider profile** (tests: `test_openshell_gateway.py`,
`test_openshell.py`)

- The profile is named `zep-dev-github-<hash of its file>`. It is imported only when
  absent and never updated, so a changed profile is a new profile.
- The GitHub token reaches OpenShell only in the child's environment, never in its
  arguments.

**Creation and Preflight** (tests: `test_lifecycle.py`, `test_checkouts.py`,
`test_grants.py`)

- Preflight makes every check before anything changes and returns a
  `CreationPlan`; creation only consumes the plan. An existing Sandbox is refused
  (destroy it first; there is no reuse), and so is a missing GitHub OpenShell
  provider without `--github-token-file`.
- A Checkout is the top of a Git working tree with a `.git` directory, under HOME,
  resolved to its real path; with no `--checkout`, the working tree containing the
  current directory. The Sandbox spec records the resolved paths. A linked
  worktree is refused, because its `.git` points into another repository's.
- The GitHub token is read only when the GitHub OpenShell provider is missing, from
  `--github-token-file` (`-` for standard input), never from `gh`.
- A Sandbox gets the current GitHub OpenShell provider and every OpenShell provider
  whose name does not start with `zep-dev-`, never a superseded zep-dev one.
- Each file under `~/agent-grants/` is uploaded to the same path under the
  Sandbox's HOME, one upload per file. Without `~/agent-grants/`, nothing is copied.
- Creation ends when the VM keeper reports ready. A failure or a VM not ready
  after ten minutes is an error naming the VM log in the Sandbox.

**Commands** (tests: `test_lifecycle.py`, `test_cli.py`, `test_openshell.py`)

- `describe` reads the Sandbox spec back from the OpenShell sandbox's environment,
  with the VM status and Kind nodes, in one exec; for a Sandbox that is not Ready
  it runs nothing inside it.
- `shell` replaces zep-dev with an OpenShell login shell, in the current directory
  if it is inside a Checkout, otherwise in HOME: only a Checkout is the same
  directory on both sides.
- `destroy` deletes without confirmation. `describe`, `shell`, `ssh-config` and
  `destroy` refuse a name that is not a Sandbox.

## Contracts and limits

- stdout carries only data: `sandbox list` prints one Sandbox name per line,
  `ssh-config` only the Host block, `describe` its text. OpenShell's own messages
  are captured.
- Registering the gateway makes `zep-dev` the OpenShell CLI's active gateway.
- The gateway's Podman driver socket is
  `$XDG_STATE_HOME/zep-dev/openshell/openshell/run/podman/<6>/driver.sock`, and a Unix
  socket path has at most 107 bytes. With the default `XDG_STATE_HOME`, HOME can be
  at most 36 characters; a longer path is refused before anything starts
  (`gateway_paths`).

## Creation flow

```
create NAME
  checkouts.resolve          real paths, under HOME, .git directories
  ensure_running             install, configure, register, start; version; profile
  refuse                     NAME exists; GitHub provider missing without a token file
  base_image, render         Base image ID, Sandbox layer, tag
  ── nothing has changed up to here ──
  create_provider            only when the GitHub OpenShell provider is missing
  build_if_absent            the Sandbox image
  create_sandbox             policy, mounts, providers, Sandbox spec as environment
  wait_until_ready, upload   Grant files
  wait_for_vm                the VM keeper's status: ready, failed or timed out
```

## Module map

| Module | Kind | Role |
| --- | --- | --- |
| `spec.py` | Configuration | Sandbox spec, layout, VM status; no I/O |
| `lifecycle.py` | Workflow | Preflight, Creation plan and the six commands |
| `cli.py` | CLI | Parses arguments, prints results |
| `checkouts.py`, `grants.py` | Integration | Checkouts and Grant files on the host |
| `sandbox_image.py`, `sandbox_policy.py`, `resources.py` | Integration | The Sandbox layer, the Sandbox policy, packaged files |
| `openshell.py`, `openshell_gateway.py` | Integration | OpenShell's CLI and formats; zep-dev's OpenShell gateway |

## Tests

- Pure functions are tested without fakes: `spec.py`, `driver_config`,
  `create_arguments`, `render_build_context`, `gateway_paths`.
- Adapters run against `FakeExecute`; every OpenShell rule uses
  `Gateway.command()` as its prefix.
- Workflows run against `FakeOpenShell` (tests/support/openshell.py), installed with
  the typed `replace(monkeypatch, real)(fake)`.
- The VM keeper runs under `sh` with stub `podman` and `sleep` executables.
- Checkouts and Grant files use real Git repositories and files in a short,
  isolated HOME.
