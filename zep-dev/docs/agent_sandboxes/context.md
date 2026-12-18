# Bounded context: Agent Sandboxes

Developer workflow: [setup](setup.md) and [usage](usage.md).
Ubiquitous language: [language.md](language.md).
Code: `src/zep_dev/agent_sandboxes/`.
Tests: `tests/agent_sandboxes/`.

## Purpose

Give an Agent an isolated environment in which it can edit code, commit changes,
build images and run integration tests without access to the Developer's working
trees or the Host's Podman socket.

The Developer links Host repositories to a Sandbox, fetches the Agent's commits
for review and decides what to publish.

Agents manage Environments with ordinary zep-dev commands inside a Sandbox. This
context does not manage those Environments, build the Sandbox image, configure the
Developer's Agent providers or install the Podman host's KVM CDI specification.

## State and ownership

| State | Where it lives | What changes it |
| --- | --- | --- |
| Sandbox existence and phase | OpenShell gateway | OpenShell sandbox lifecycle operations |
| Sandbox spec | Name on the gateway, image and VM memory in the Sandbox environment | Fixed at creation |
| Links | Sandbox's operational directory on the Host | Link and unlink; destruction removes the directory |
| Agent's branches and working tree | Sandbox repository | Git and filesystem operations inside the Sandbox |
| Fetched branches | Remote-tracking refs in the Host repository | Git fetch; the refs survive unlink and destruction |
| VM startup result | Status file in the Sandbox | VM keeper at each start |
| Provider credentials | OpenShell gateway | Provider management, independent of any one Sandbox |

## Context map and external relationships

Upstream and downstream describe contract direction, as in the
[Development Environments context map](../development_environments/context.md#context-map-and-external-relationships).

| Context, dependency or consumer | Direction | Relationship |
| --- | --- | --- |
| OpenShell v0.1.12: CLI, gateway, Podman driver, supervisor | Upstream | We conform to its CLI, its JSON and YAML formats and its terms, at one pinned version. `openshell.py` and `openshell_gateway.py` translate between the Sandbox model and OpenShell. |
| Podman, podman machine, QEMU, KVM, gvproxy, virtiofsd | Upstream | Used inside the Sandbox by the VM keeper. |
| [Sandbox image](../../../sandbox-image/Containerfile) | Upstream | Provides the `dev` user, Agents, toolchain, VM disk and QEMU wrapper. |
| Git and SSH | Upstream | Transfer commits over OpenShell SSH, never through a writable Host mount. |
| GitHub and Nexus | Upstream | Read through the corresponding OpenShell provider profiles. |
| Agents, harness | Downstream | Run inside a Sandbox and rely on its environment: `CONTAINER_HOST` for the VM's Podman, `KIND_EXPERIMENTAL_PROVIDER=podman`. |
| The Developer's SSH client, VS Code Remote-SSH | Downstream | Consume the `ssh-config` block. |
| [Development Environments](../development_environments/context.md) | Separate bounded context | Neither context imports the other. Agents create Environments inside a Sandbox; this context never creates or reads one. |
| [CI](../ci/context.md) | Separate bounded context | No relationship. |
| Tool installation (`infrastructure/tool_installation.py`) | Shared infrastructure | Installs the pinned OpenShell binaries and checks their hashes. |

## Rules

### Isolation

Treat everything running inside the Sandbox, including the VM, as untrusted by the Host.

- Never mount a Host repository into a Sandbox or run Host Git in a repository
  writable by the Agent. Transfer commits over Git's SSH transport.
- Use the Host’s records to determine which repositories are linked and where
  to fetch their branches. The Agent cannot choose a Host destination.
- Run builds and Kind clusters using the VM's Podman, never the Host's Podman socket.
- VM traffic leaves through the OpenShell sandbox, so the Sandbox policy applies
  to it too. OpenShell substitutes provider credentials at allowed endpoints.
  Linking a repository does not restrict provider access to that repository.

See `test_repositories.py`, `test_openshell.py`, `test_sandbox_policy.py` and the
[workstation checks](#workstation-acceptance-checks).

### Sandbox image and VM

Tests: `test_sandbox_image.py`, `test_spec.py`,
`test_vm_keeper.py`, `test_openshell.py`.

- `sandbox_image.resolve` checks the local image contract label and records the
  immutable ID. OpenShell runs that ID. `spec.py` and the Containerfile agree on
  uid 1000, `/home/dev`, the runtime directory and the VM disk environment variable.
- The Containerfile pins the x86-64 QEMU disk by digest. Keep the disk compatible
  with the Podman minor version in Fedora. The QEMU wrapper uses the VM memory
  tmpfs because OpenShell blocks `memfd_create`. `VmMemory` sizes the guest,
  tmpfs and outer Sandbox limit separately.
- The VM keeper is the Sandbox's main process. It initialises the VM once from
  the baked disk. The VM shares the Sandbox's `~/git` and `~/.config/containers`,
  so it sees Sandbox repositories linked after startup. Neither path is on the Host.
- At each start the keeper refreshes proxy trust and placeholder files, starts the
  VM, configures guest trust, attempts to bound guest writeback, then lists and
  starts Kind nodes. Failed discovery is not an empty list. On startup failure the
  keeper records the failed step and stays up for inspection. TERM triggers a
  best-effort guest sync, not a guarantee of a clean shutdown.
- The VM status file records startup, not continuing health. A slow VM reports
  `starting` at the ten-minute deadline. A failed OpenShell exec is a separate error.

### Sandbox policy

Tests: `test_sandbox_policy.py`.

- Every Sandbox gets the packaged policy, with the Sandbox runtime directory and
  the VM memory directory added by a structured edit (`sandbox_policy.render`).
- Landlock is a hard requirement: if the filesystem section cannot be applied, the
  OpenShell sandbox fails to start rather than running with it partly applied
  (OpenShell v0.1.12, how-it-works/policies/schema).

### OpenShell gateway

Tests: `test_openshell_gateway.py`, `test_openshell.py`.

- zep-dev has its own OpenShell gateway, `zep-dev` on `https://127.0.0.1:17680`, at
  one pinned OpenShell version (`openshell.VERSION`). Every command first runs
  `openshell_gateway.ensure_running()`, which installs the pinned binaries with
  checked hashes, and configures, registers and starts the gateway if nothing answers
  on its port. The gateway is started in a session of its own and outlives the
  command.
- A running OpenShell gateway of another version is refused, with the pid zep-dev
  recorded when it started it, if that process still runs.
- After registration, gateway commands use `Gateway.command()`: the pinned binary, then
  `-g zep-dev`. `Gateway` is returned only by `ensure_running()`, so no call can reach
  another OpenShell gateway.
- The gateway runs with a fixed environment (`gateway_environment`): the caller's
  `OPENSHELL_*` settings are excluded. Its state and configuration are separate
  from the CLI's. Generate certificates in that environment because `generate-certs`
  also registers a CLI gateway named `openshell` in `$XDG_CONFIG_HOME`.

### Providers and creation

Tests: `test_providers.py`, `test_openshell_gateway.py`,
`test_openshell.py`, `test_lifecycle.py`.

- After gateway startup, `lifecycle.preflight` resolves the image and requested
  repositories, refuses an existing Sandbox or duplicate Sandbox repository names
  and reads credentials for missing providers only. For each, use the Host environment
  or, if none of its variables are set, the [Host's GHCR login or Maven server](setup.md#github-and-nexus).
  Report the source of each new provider without printing credential values.
  Report all missing or malformed inputs together before creating any provider.
- Provider names are `zep-dev-<kind>-<profile hash>`. A profile change gives a
  new provider. Only creation of missing providers needs the profile catalogue.
  Import absent profiles after a successful listing. Pass secrets in the child
  environment, never as command arguments.
- Attach the current GitHub and Nexus providers and all Developer providers whose
  names do not start with `zep-dev-`.
  Credential-bearing endpoints belong in provider profiles, not also in the
  policy's uninspected TLS relays. Git uses the GitHub placeholder and rewrites
  common GitHub SSH origins to HTTPS (`SANDBOX_ENVIRONMENT`).
- Wait for OpenShell readiness, then VM startup, before linking. Attempt all
  requested links. On failure leave the Sandbox and successful Links in
  place, report failures and do not enter the shell.

### Repository identity and linking

Tests: `test_repositories.py`, `test_lifecycle.py`, `test_cli.py`.

- The Developer selects a worktree. It supplies the checked-out branch and Git
  identity. Its resolved Git common directory identifies the Host repository
  across all worktrees. Refuse HTTP(S) origin userinfo without printing the URL.
- `repositories.sandbox_repository_name` derives the Sandbox repository name from the
  main worktree or bare repository, preserving relative paths between siblings.
  A Sandbox cannot link one Host repository twice or give two Sandbox
  repositories the same name.
- Link pushes the current branch and tags, not working-tree changes. The
  Sandbox repository checks out its own local branch without an upstream.
  Later pushes update remote-tracking refs without moving the Agent's branch.
- Record the Link on the Host only after checkout succeeds. If linking stops
  partway through, the Developer can rerun it. A remote alone does not mean
  the repositories are linked.

### Unlinking and destruction

Tests: `test_repositories.py`, `test_lifecycle.py`, `test_cli.py`.

`unlink` removes selected Sandbox repositories and their Links. `destroy` deletes
one Sandbox without first removing individual repositories. Both leave the Git
remotes and fetched branches on the Host. Destruction does not prompt.

Before fetching any branches, check every selected repository:

- The Sandbox repository has a checked-out branch with a commit, a clean index
  and working tree (including non-ignored untracked files), and no stashes.
- The Host repository exists. A missing remote is allowed, but a remote named
  after the Sandbox must still point to the expected destination.

Fetch all local branches from every selected Sandbox repository before removing
any. Never stage, switch branches or commit on the Agent's behalf. If a check or
fetch fails, all Sandbox repositories and Links remain intact. Earlier successful
fetches remain on the Host. Removal itself is not transactional.

| Command | Requires OpenShell phase `Ready` | Requires readable list of Links | Fetches branches from |
| --- | --- | --- | --- |
| `unlink` | Yes | Yes | Selected repositories |
| `unlink --discard` | Yes | Yes | None |
| `destroy` | Only with Links | Yes | All linked repositories |
| `destroy --discard` | No | No | None |

`--discard` skips the checks above and the fetch. `unlink` still checks that the
selected repositories are linked. If a Host repository has moved, pass its exact
recorded common directory to `unlink --discard`.

These operations assume no concurrent writers. Fetching branches does not preserve
ignored files, extra worktrees, tag-only commits or reflogs.

### Observation and entry

Tests: `test_lifecycle.py`, `test_cli.py`, `test_openshell.py`.

- `describe` reads the spec, startup result and Kind nodes in one exec on a Ready
  Sandbox. A failed Podman query leaves nodes unknown and supersedes a previous
  ready message. On other phases `describe` runs nothing inside the Sandbox.
- If the current Host repository is linked, `shell` starts at the root of its
  Sandbox repository. Otherwise it starts in HOME. `ssh-config` prints
  OpenShell's `Host` block.
- `denials` reads the supervisor's rolling log buffer and can follow new events.

## Contracts and limits

### Git transfer

```text
Host repository                       Sandbox repository
refs/heads/<branch> ─── push ───────► refs/remotes/host/<branch>
refs/tags/* ─────────── link ───────► refs/tags/*
refs/remotes/NAME/* ◄── fetch ─────── refs/heads/*
```

The Host remote is named after the Sandbox (`NAME`). OpenShell supplies the SSH
alias. Link pushes tags for `git describe`. Before removal, zep-dev fetches from
the known Sandbox URL without importing tags or pruning previously fetched branches.

### Host files

`SandboxHostPaths` locates each Sandbox's operational directory under
`$XDG_STATE_HOME/zep-dev/sandboxes/NAME` (default state home `~/.local/state`).
Refuse a symlink at that directory. Before creating a new Sandbox, remove any
stale directory for that name and initialise an empty `repositories` file.

- `repositories` records one absolute Git common directory per Link. Replace it
  atomically after each successful link or removal. An empty file means no Links.
  A missing file means the Links are unknown. `describe` reports the difference.
- `ssh_config` holds OpenShell's `Host` block. Refresh it before use so changes
  to OpenShell's SSH configuration take effect.

### Command output and gateway limits

- `list` prints one Sandbox name per line, `ssh-config` only the `Host` block,
  `describe` its report and `denials` the matching log lines. Progress goes to
  stderr, including the VM keeper's steps while `create` waits for the VM.
- Registering the gateway makes `zep-dev` the OpenShell CLI's active gateway.
- The gateway's Podman driver socket is
  `$XDG_STATE_HOME/zep-dev/openshell/openshell/run/podman/<6>/driver.sock`, and a Unix
  socket path has at most 107 bytes. With the default `XDG_STATE_HOME`, HOME can be
  at most 36 characters; a longer path is refused before anything starts
  (`gateway_paths`).

## Creation flow

```
create NAME [--link [PATH]]... [--enter]
  ensure_running       resolve the pinned tools, start or check the gateway
  preflight            resolve inputs and plan providers
  initialise           initialise the empty list of Links on the Host
  create_sandbox       missing providers, policy, image ID, environment and keeper
  wait_until_ready     OpenShell phase
  wait_for_vm_startup  keeper startup result
  link                 resolve each path again, transfer, check out, record
  shell                only if requested and all repositories were linked
```

## Module map

| Module | Kind | Role |
| --- | --- | --- |
| `spec.py` | Configuration | Sandbox spec, layout, VM status; no I/O |
| `lifecycle.py` | Workflow | Creation, checks and fetches before removal, command ordering |
| `cli.py` | CLI | Parses arguments, prints results |
| `host_files.py` | Integration | Private, atomic replacement of Host state and credentials |
| `repositories.py` | Integration | Repository identity, Links, Git over SSH and checks before removal |
| `providers.py` | Integration | Provider profiles and credentials |
| `sandbox_image.py`, `sandbox_policy.py`, `resources.py` | Integration | Local image contract, policy and packaged files |
| `openshell.py`, `openshell_gateway.py` | Integration | OpenShell's CLI and formats; zep-dev's OpenShell gateway |

[Architecture tests](../../tests/test_architecture.py) enforce the boundaries:
only the root CLI may import this context from outside, to register commands.
Non-CLI modules do not import Click or CLI modules. Sandbox integrations do not
import lifecycle code. `spec.py` does no I/O and imports no other zep-dev module.

## Tests

- Pure functions are tested without fakes: `spec.py`, `driver_config`,
  `create_arguments`, `sandbox_policy.render`, `gateway_paths`.
- Adapters run against `FakeExecute`; every OpenShell rule uses
  `Gateway.command()` as its prefix.
- Workflows run against `FakeOpenShell` (tests/support/openshell.py), installed with
  the typed `replace(monkeypatch, real)(fake)`.
- The VM keeper runs under `sh` with stub `podman`, `keytool` and `sleep` executables.
- Repository tests run real Git and the Sandbox scripts in isolated directories,
  replacing SSH with local transport. They do not test OpenShell SSH, the proxy,
  KVM or Kind. Repeat the [workstation checks](#workstation-acceptance-checks)
  after changing those integrations, the image or the pinned OpenShell version.

## Workstation acceptance checks

Use two disposable sibling clones, HCS and energy-workbench-server, a test Sandbox
name and an otherwise idle test environment. Do not restart a shared gateway.

1. Create with both links and `--enter`. Check the user, branch, commit, tags,
   working directory and both paths from the Sandbox and VM. Verify `shell` from
   a linked repository and from elsewhere, and connect with VS Code over SSH.
2. Confirm GitHub fetch works and the read-only grant refuses publishing using a
   controlled test repository. Run `make integration-test` in the HCS
   Sandbox repository.
3. Commit in both Sandbox repositories, create a Sandbox-only tag and fetch on
   the Host. Check that only the remote-tracking refs for the Sandbox changed.
   Push a rebased branch from the Host;
   check `host/<branch>` changed without moving the Agent's branch.
4. Restart the test Sandbox with OpenShell. Check that Git, Podman and the Kind
   cluster are usable, not just that startup completed.
5. Leave unfinished work in one Sandbox repository. Verify `destroy` refuses to
   proceed and both repositories remain. Finish the work, unlink one and destroy
   the Sandbox. Check both final commits on the Host and that the operational
   directory is gone.
6. Recreate the same name, reuse its remote and verify SSH connects. Exercise
   selected `unlink --discard` and stopped `destroy --discard` with disposable work.
