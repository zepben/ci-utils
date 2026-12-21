# Bounded context: Agent Sandboxes

Developer workflow: [setup](setup.md) and [usage](usage.md).
Ubiquitous language: [language.md](language.md).
[Code](../../src/zep_dev/agent_sandboxes/) · [Tests](../../tests/agent_sandboxes/)

## Purpose

The Developer creates a named Sandbox on the Host, chooses what the Agent can
read and change, then reviews and recovers the work. Agent Sandboxes owns
creation, entry, inspection and destruction. It gives the Agent a private VM
for builds and Kind without sharing the Host's Podman socket.

When an Agent runs
`zep-dev environment create` inside a Sandbox, **Development Environments**
owns the resulting Environment. Agent Sandboxes starts the VM and existing
Kind nodes but does not interpret a Template or manage an Environment.

The Developer installs the KVM CDI specification, builds the Sandbox image and
registers any Agent providers on the Host. zep-dev manages the GitHub and Nexus
providers on its own OpenShell gateway.

## State and ownership

| State | Where it lives | What changes it |
| --- | --- | --- |
| Sandbox existence and phase | OpenShell gateway | OpenShell sandbox lifecycle operations |
| Sandbox spec | Name on the gateway, image and VM memory in the Sandbox environment | Fixed at creation |
| Agent snapshots | `agents/` in the Sandbox's operational directory on the Host | Copied at creation; removed at destruction |
| Repository selection | Sandbox's operational directory on the Host | Fixed at creation; destruction removes the directory |
| Mount source | Host file or directory | The Developer retains it. The Sandbox has read-only access through the Mount. |
| Clone | Independent Sandbox repository | The Agent edits and commits. Normal destruction fetches branches, then deletes the repository. |
| Bind | Existing Host directory | Both sides edit the same files. Destruction leaves the directory alone. |
| Worktree | Managed Host checkout beside the main working tree | zep-dev creates and removes the checkout through Git. The Host retains the branch. |
| Fetched Clone branches | Remote-tracking refs in the Host repository | Fetch can move the refs, even after reuse of a Sandbox name. |
| VM startup result | Status file in the Sandbox | VM keeper at each start |
| Provider credentials | OpenShell gateway | Provider management, independent of any one Sandbox |

## Context map and external relationships

Upstream and downstream describe contract direction, as in the
[Development Environments context map](../development_environments/context.md#context-map-and-external-relationships).

| Context, dependency or consumer | Direction | Relationship |
| --- | --- | --- |
| OpenShell v0.1.12: CLI, gateway, Podman driver, supervisor | Upstream | We conform to its CLI, its JSON and YAML formats and its terms, at one pinned version. `openshell.py` and `openshell_gateway.py` translate between the Sandbox model and OpenShell. |
| Podman, podman machine, QEMU, KVM, gvproxy, virtiofsd | Upstream | Used inside the Sandbox by the VM keeper. |
| [Sandbox image](../../../sandbox-image/Containerfile) | Upstream | Provides the `dev` user, protected Agent mount point, toolchain, VM disk and QEMU wrapper. |
| Git and SSH | Upstream | Git manages Worktree registrations and locks. Only Clones transfer commits over OpenShell SSH. |
| GitHub and Nexus | Upstream | Read through the corresponding OpenShell provider profiles. |
| Agents | Downstream | Run inside a Sandbox and rely on its environment: `CONTAINER_HOST` for the VM's Podman, `KIND_EXPERIMENTAL_PROVIDER=podman`. |
| The Developer's SSH client, VS Code Remote-SSH | Downstream | Consume the `ssh-config` block. |
| [Development Environments](../development_environments/context.md) | Separate bounded context | Neither context imports the other. Agents create Environments inside a Sandbox; this context never creates or reads one. |
| [CI](../ci/context.md) | Separate bounded context | No relationship. |
| Tool installation (`infrastructure/tool_installation.py`) | Shared infrastructure | Installs the pinned OpenShell binaries and checks their hashes. |

## Rules

### Isolation

Treat everything running inside the Sandbox, including the VM, as untrusted by the Host.

- An explicit Bind grants write access to an existing Host directory, including
  `.git`, hooks, configuration, ignored files and uncommitted work. The Developer
  trusts the Agent with that directory, including code the Host may later run.
- Worktrees give the Agent writable access to the Host Git common directory,
  including other worktrees' administrative data. A lock guards against pruning
  and accidental replacement, not a malicious writer with the same access.
- For Clones, transfer commits over Git's SSH transport. Use the Host's records
  to determine where to fetch branches, never paths supplied by the Agent.
- Reject writable Host paths that overlap each other, zep-dev state, the
  operational directory or a selected Clone's Git common directory.
- Run builds and Kind clusters using the VM's Podman, never the Host's Podman socket.
- VM traffic leaves through the OpenShell sandbox, so the Sandbox policy applies
  to it too. OpenShell substitutes provider credentials at allowed endpoints.
  Repository selection does not restrict provider access.

See `test_repositories.py`, `test_openshell.py`, `test_sandbox_policy.py` and the
[workstation checks](#workstation-acceptance-checks).

### Sandbox image and VM

Tests: `test_sandbox_image.py`, `test_spec.py`,
`test_vm_keeper.py`, `test_openshell.py`.

- `sandbox_image.resolve` checks the local image contract label and records the
  immutable ID. OpenShell runs that ID. `spec.py` and the Containerfile agree on
  uid 1000, `/home/dev`, the runtime directory and the VM disk environment variable.
  Contract 3 adds an empty `/opt/agents/bin` after system tools on PATH. The image
  requires `~/git` owned by `dev` before Podman mounts Worktrees there,
  or the parent can be root-owned and sibling Clones fail.
- The Containerfile pins the x86-64 QEMU disk by digest. Keep the disk compatible
  with the Podman minor version in Fedora. The QEMU wrapper uses the VM memory
  tmpfs because OpenShell blocks `memfd_create`. `VmMemory` sizes the guest,
  tmpfs and outer Sandbox limit separately.
- The VM keeper is the Sandbox's main process. It initialises the VM once from
  the baked disk. The VM shares the Sandbox's `~/git` and `~/.config/containers`,
  plus Binds and Worktree Git common directories at their absolute Host paths.
  At each boot the keeper enters each Bind and Worktree in the guest. This
  activates lazy virtiofs submounts before containers mount the parent.
- At each start the keeper refreshes proxy trust and placeholder files, starts the
  VM and refreshes guest trust. It copies the guest CA stores for container
  overlays and stops the socket-activated Podman service so the next client
  picks up the new configuration. It then attempts to bound guest writeback
  and starts existing Kind nodes. Failed discovery is not an empty list. On startup failure the
  keeper records the failed step and stays up for inspection. TERM triggers a
  best-effort guest sync, not a guarantee of a clean shutdown.
- The VM status file records startup, not continuing health. A slow VM reports
  `starting` at the ten-minute deadline. A failed OpenShell exec is a separate error.

### Sandbox policy

Tests: `test_sandbox_policy.py`.

- [The packaged policy](../../src/zep_dev/resources/agent_sandboxes/policy.yaml)
  requires Landlock. `sandbox_policy.render` adds writable paths for the
  runtime directory, VM memory, Binds and Worktree Git common directories.
  Worktree files are already under the writable Sandbox home. The Podman
  driver makes Mounts and Agent snapshots read-only.
- OpenShell terminates TLS for the public endpoints in the packaged policy
  and permits read-only HTTP requests. A permitted CDN address alone must not
  grant access to other sites served from that address.
- Provider profiles govern authenticated endpoints separately. For example,
  the [GitHub profile](../../src/zep_dev/resources/agent_sandboxes/github-provider-profile.yaml)
  permits the POSTs needed for Git fetch and GHCR token negotiation, not Git
  push or image publication. The public read-only rules do not describe what
  a Developer's Agent provider permits.

### OpenShell gateway

Tests: `test_openshell_gateway.py`, `test_openshell.py`.

- zep-dev has its own OpenShell gateway, `zep-dev` on `https://127.0.0.1:17680`, at
  one pinned OpenShell version (`openshell.VERSION`). Every command first runs
  `openshell_gateway.ensure_running()`, which installs the pinned binaries with
  checked hashes, and configures, registers and starts the gateway if nothing answers
  on its port. The gateway is started in a session of its own and outlives the
  command.
- The Podman driver permits bind mounts. The driver uses shared SELinux
  labelling so another Sandbox can use the same sources. Changes to the driver
  configuration take effect the next time the gateway starts. zep-dev does not
  restart a running gateway to apply them.
- A running OpenShell gateway of another version is refused, with the pid zep-dev
  recorded when it started it, if that process still runs.
- After registration, gateway commands use `Gateway.command()`: the pinned binary, then
  `-g zep-dev`. `Gateway` is returned only by `ensure_running()`, so no call can reach
  another OpenShell gateway.
- The gateway runs with a fixed environment (`gateway_environment`): the caller's
  `OPENSHELL_*` settings are excluded. Its state and configuration are separate
  from the CLI's. Generate certificates in that environment because `generate-certs`
  also registers a CLI gateway named `openshell` in `$XDG_CONFIG_HOME`.

### Mounts and Agent snapshots

Read `sandboxes.yaml` from the Developer's Host configuration, never by
searching a selected repository. An Agent may have edited that repository. A missing
configuration file supplies neither Agents nor Mounts.

Tests: `test_mounts.py`, `test_config.py`, `test_spec.py`, `test_vm_keeper.py`.

- Add command-line Mounts to the configured ones. Resolve relative sources
  against the Host working directory only for `--mount`. Derive the default
  target relative to the Host home before following source symlinks.
- Resolve the source on the Host before passing it to Podman so SELinux
  relabelling applies to the target, not the link. Reject sources overlapping
  zep-dev state. Targets must be strictly inside the Sandbox home and cannot
  overlap each other or paths reserved for repositories, state or generated
  configuration (`spec.Mount`, `check_mount_targets`).

#### Agent snapshots

Tests: `test_config.py`, `test_agents.py`, `test_spec.py`, `test_lifecycle.py`, `test_openshell.py`.

- Each configured Agent must name a readable, executable regular file outside
  zep-dev state. Resolve symlinks on the Host.
- Snapshot each executable under its configured name before recording Worktrees.
  Check the opened source against preflight before and after copying, using the same
  descriptor for the copy. Remove incomplete snapshots if any copy fails.
  The copies must have independent inodes: Podman relabels them, and Host upgrades
  must not change them. Preflight and copying never run the executables.
- Mount only the snapshots directory read-only at `/opt/agents/bin` when nonempty.
  Provider profiles, not Agent selection, define which programs can use credentials.

### Providers and creation

Tests: `test_providers.py`, `test_openshell_gateway.py`,
`test_openshell.py`, `test_lifecycle.py`.

- After gateway startup, `lifecycle.preflight` resolves the image and requested
  repositories, refuses an existing Sandbox or duplicate Sandbox repository names
  and reads credentials for missing providers only. For each, use the Host environment
  or, if none of its variables are set, the [Host's GHCR login or Maven server](setup.md#github-and-nexus).
  Report the source of each new provider without printing credential values.
  Collect credential errors for the missing providers before creating any provider.
- Provider names are `zep-dev-<kind>-<profile hash>`. A profile change gives a
  new provider. Only creation of missing providers needs the profile catalogue.
  Import absent profiles after a successful listing. Pass secrets in the child
  environment, never as command arguments.
- Attach the current GitHub and Nexus providers and all Developer providers whose
  names do not start with `zep-dev-`.
  Replacing a Host token does not update an existing provider. See
  [credential replacement](setup.md#github-and-nexus). Git uses the GitHub
  placeholder and rewrites common GitHub SSH origins to HTTPS (`SANDBOX_ENVIRONMENT`).
- Record the complete selection on the Host before provisioning. An empty
  selection remains known even if VM startup fails.
- Wait for OpenShell readiness and VM startup, then attempt every clone. Report
  the Sandbox ready only after all clones succeed. If any fail, report the
  failures, keep the Sandbox for recovery and skip `--enter`.

### Repository selection

Tests: `test_repositories.py`, `test_lifecycle.py`, `test_cli.py`.

- The Developer selects Host repositories and directories at creation. The selection
  is fixed for the lifetime of the Sandbox. Changing it requires a new Sandbox.
  The Developer and Agent can still exchange commits and create branches.
  Repositories the Agent creates independently are not part of automatic recovery.
- Clone and Worktree paths must lie inside the working tree Git reports.
  Host Git commands ignore inherited [repository-local variables](https://git-scm.com/docs/git-rev-parse#Documentation/git-rev-parse.txt---local-env-vars)
  so the caller's repository cannot override the selection. For both modes refuse
  HTTP(S) userinfo in the first fetch URL for `origin` without printing the URL.
- A Clone requires a Git identity and a checked-out branch with a commit. The
  resolved Git common directory identifies the repository across worktrees.
- A Bind shares exactly the resolved directory, defaulting to the current
  directory. It neither discovers repositories nor inspects Git configuration.
  Validate every requested path, then collapse duplicate and nested Binds
  before checking for overlaps. Keep the remaining Binds in request order.
  Binds and Worktree common directories keep their absolute Host paths in both
  the Sandbox and VM. These paths cannot contain the `:` used to separate them.
- Clones and Worktrees share the `~/git/<name>` namespace. Derive the name
  from the main working tree or bare repository. Refuse duplicate names there.
  A Bind may have the same basename because its destination is its Host path.
  Relative paths between siblings only work if they remain siblings.

- Clone pushes the selected branch's tip at transfer time and the tags, not
  working-tree changes. Switching the Host worktree during VM startup does not
  change the selected branch. The Sandbox repository checks out its own branch
  without an upstream. Later pushes update remote-tracking refs without moving
  the Agent's branch.

### Managed Worktrees

Tests: `test_worktrees.py`, `test_lifecycle.py`, `test_openshell.py`, `test_vm_keeper.py`.

- Resolve the starting commit for a new branch during Preflight. Use the Sandbox
  name as the local branch. Reuse an available branch without changing its tip,
  or create it from the selected commit. Refuse an occupied branch or destination.
- Git creates a locked checkout in `worktrees/NAME/<repo>` beside the main
  working tree. The working tree appears as `~/git/<repo>` in the Sandbox.
  Keep native absolute Git pointers. Share only the checkout and its common
  directory, not the main working files. Worktree creation neither requires nor
  configures a Git identity. Git resolves it in the Sandbox when committing.
- Git locks protect managed Worktrees from pruning. Disable automatic pruning
  of invisible Host worktrees with `gc.worktreePruneExpire=never` in the Sandbox.
  This does not prevent explicit `git worktree prune`.

### Destruction

Tests: `test_repositories.py`, `test_worktrees.py`, `test_lifecycle.py`, `test_cli.py`.

`destroy` deletes the whole Sandbox without prompting. It leaves Git remotes and
fetched branches on the Host. Normal destruction requires a readable selection
and, when fetching Clones, OpenShell phase `Ready`. Binds require no checks or fetching. Deleting
the Sandbox removes the mounts, not the Host files or any changes to them.

Before fetching any branches, check every Worktree and Clone:

- A managed Worktree must match the recorded repository, location and unique
  Git lock reason, even with `--discard`. Normally it must also be clean and on
  a branch. Shared stashes are not Worktree-local and do not block removal.
- Each Clone has a checked-out branch with a commit, a clean index
  and working tree (including non-ignored untracked files), and no stashes.
- The Host repository exists. A missing remote is allowed, but a remote named
  after the Sandbox must still point to the expected destination.

Fetch all local branches from every selected Sandbox repository before deleting
the Sandbox. Never stage, switch branches or commit on the Agent's behalf. If
any check or fetch fails, keep the Sandbox and Host record intact. Earlier
successful fetches remain on the Host. A missing or incomplete clone can block
destruction; recover work manually before using `destroy --discard`.

After deleting the Sandbox, recheck ownership and let Git remove each managed
Worktree. Never remove a branch or recursively delete a Worktree. Keep the Host
record until cleanup succeeds. `destroy` can finish that cleanup without a
Sandbox, including after partial creation. Skip only destinations with neither
files nor registration. Refuse a missing checkout with an existing registration.

`destroy --discard` skips unfinished-work checks and fetching. It can remove a
dirty managed Worktree, but cannot remove a Worktree without proof of ownership.
A missing record permits discarding an existing Sandbox without Worktree
cleanup. A malformed record still blocks destruction: it might identify Host
files that need cleanup.

These operations assume no concurrent writers. Fetching branches does not preserve
ignored files, extra worktrees, tag-only commits or reflogs.

### Observation and entry

Tests: `test_lifecycle.py`, `test_cli.py`, `test_openshell.py`.

- `describe` reads the spec, startup result and Kind nodes in one exec on a Ready
  Sandbox. A failed Podman query leaves nodes unknown and supersedes a previous
  ready message. On other phases `describe` runs nothing inside the Sandbox.
- `shell` preserves the current directory inside a Bind. Otherwise it enters
  the Clone or Worktree matching the Host Git common directory. If the
  directory is missing, warn and start in HOME. From elsewhere, start in HOME.
- `ssh-config` refreshes the Host file and prints the same OpenShell `Host`
  block. The Developer's SSH client reads it through an `Include`. Clone
  transfers run by zep-dev select that file directly with `ssh -F`.
- `denials` filters the gateway's rolling Sandbox log for denied or blocked
  events and can follow new entries.

## Contracts and limits

### Git transfer

```text
Host repository                       Sandbox repository
refs/heads/<branch> ─── push ───────► refs/remotes/host/<branch>
refs/tags/* ─────────── clone ──────► refs/tags/*
refs/remotes/NAME/* ◄── fetch ─────── refs/heads/*
```

The Host remote is named after the Sandbox (`NAME`). OpenShell supplies the SSH
alias. Clone pushes tags for `git describe`. Before destruction, zep-dev fetches from
the known Sandbox URL without importing tags or pruning previously fetched branches.
The fetch refspec allows non-fast-forward updates. A remote-tracking ref is not
an archive of each Sandbox that used that name.

### Host files

`SandboxHostPaths` locates each Sandbox's operational directory under
`$XDG_STATE_HOME/zep-dev/sandboxes/NAME` (default state home `~/.local/state`).
Refuse a symlink at that directory. Before creating a new Sandbox, remove any
stale directory for that name unless it records Worktrees. In that case
require the Developer to finish cleanup with `destroy` before reusing the name.

- Write `repositories` atomically once as JSON. Two arrays are required:
  `clones` holds absolute Git common directories and `binds` holds absolute
  directory paths. `worktrees` records the common directory, Sandbox name
  and unique ownership ID for each managed Worktree. Its absence in old JSON
  means no Worktrees. Read pre-JSON records as clone-only (one absolute path per
  line, empty means none). A missing record means the selection is unknown.
  `describe` shows the selection even when stopped or after a failed clone.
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
  at most 36 bytes; a longer path is refused before anything starts
  (`gateway_paths`).

## Creation flow

```
zep-dev sandbox create NAME [options]
  ensure_running       resolve the pinned tools, start or check the gateway
  preflight            resolve inputs and plan providers
  snapshot_agents      copy selected Host executables, if any
  record               write the complete selection on the Host
  worktrees.create     create locked Host checkouts, retaining all branches
  create_sandbox       missing providers, policy, image ID, mounts, environment and keeper
  wait_until_ready     OpenShell phase
  wait_for_vm_startup  keeper startup result
  clone                transfer each selected Clone branch and tags, check out
  shell                only if requested and all clones succeeded
```

## Module map

| Module | Kind | Role |
| --- | --- | --- |
| `spec.py` | Configuration | Sandbox spec, layout, VM status; no I/O |
| `lifecycle.py` | Workflow | Creation, checks and fetches before destruction, command ordering |
| `cli.py` | CLI | Parses arguments, prints results |
| `config.py`, `mounts.py` | Integration | Read the Developer's Sandbox configuration and select read-only Mounts |
| `agents.py` | Integration | Resolve and snapshot Agent executables |
| `host_files.py` | Integration | Private, atomic replacement of Host files |
| `repositories.py` | Integration | Repository selection, Git over SSH and checks before destruction |
| `worktrees.py` | Integration | Plan, create, verify and remove managed Git worktrees |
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

1. Clone both repositories with `--enter`. Check the user, branch, commit, tags,
   working directory and both paths from the Sandbox and VM. Verify `shell` from
   a selected repository and from elsewhere, and connect with VS Code over SSH.
2. Confirm GitHub fetch works and the GitHub profile refuses publishing using a
   controlled test repository. Run `make integration-test` in the HCS
   Clone.
3. Commit in both Sandbox repositories, create a Sandbox-only tag and fetch on
   the Host. Check that only the remote-tracking refs for the Sandbox changed.
   Push a rebased branch from the Host;
   check `host/<branch>` changed without moving the Agent's branch.
4. Restart the test Sandbox with OpenShell. Check that Git, Podman and the Kind
   cluster are usable, not just that startup completed.
5. Leave unfinished work in one Sandbox repository. Verify `destroy` refuses to
   proceed and both repositories remain. Finish the work and destroy
   the Sandbox. Check both final commits on the Host and that the operational
   directory is gone.
6. Recreate the same name, reuse its remote and verify SSH connects. Exercise
   `destroy --discard` on a stopped Sandbox with disposable work.
7. Create with a Bind and a Clone. Check `dev` owns `~/git` and writes
   to files and `.git` in the Bind reach the Host. Build an image and run a
   container mounting the Bind's absolute Host path, not `~/git`. Verify it can
   write the Bind before and after restart. Destroy and verify only the Clone
   was fetched and the bound files remain on the Host.
8. Create two Sandboxes with `--worktree` for the same repository. For one,
   mount `~/.gitconfig` read-only and check `git var GIT_AUTHOR_IDENT` in the
   Sandbox Worktree. Verify separate working files and indexes, shared branches, Git access in the VM,
   and `make integration-test` in HCS. Check dirty removal is refused, then
   discard only the disposable task. Verify both branches and the sibling remain.
9. Configure a standalone Agent and a read-only Mount. Verify the snapshot
   runs from `/opt/agents/bin`, neither the snapshot nor the Mount is writable,
   and the Sandbox home remains writable. After destruction verify the Host
   executable and Mount source remain.
