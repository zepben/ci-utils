# Agent Sandboxes

Complete [Host setup](setup.md) first. Run `zep-dev sandbox` on your workstation,
not in dev-env. Each Sandbox has its own Podman VM for builds and Kind.

## Select repositories

Choose which repositories and directories to share. You can mix modes in one
Sandbox. To change the selection later, create a new Sandbox.

| Option | What the Agent sees | What changes on the Host |
| --- | --- | --- |
| `--clone` | Independent repository at `~/git/<name>` | A Git remote and fetched commits. You decide what to merge. |
| `--worktree` | Separate checkout at `~/git/<name>` | A managed checkout and shared Git state, including branches, configuration and hooks. |
| `--bind` | An existing directory at its absolute Host path | All edits, deletions and commits take effect immediately. |

Repeat any of these options with a path. Without a path, `--bind` shares the
current directory. `--clone` and `--worktree` select the repository containing
it. Clone and Worktree names must
be unique. If a build expects siblings such as `../energy-workbench-server`,
use Clones or Worktrees for both, or Bind both existing siblings. A Bind and a
Clone need not share a parent in the Sandbox.

Use `--mount 'OUTER[:INNER]'` for an extra [read-only Mount](setup.md#mounts).
Unlike a `mounts` entry in the configuration file, the command line also accepts
a relative Host path. Quote `~` so the shell leaves the Sandbox path alone.

The examples below are alternatives. Each starts in `~/git/hosting-capacity-service`
on the Host. `--enter` opens a shell after creation; `exit` returns to the Host
without stopping the Sandbox. VM memory defaults to `8Gi`; use `--vm-memory 12Gi`
to change it at creation.

## Clone for independent work

```sh
# Host, on branch auth-check
zep-dev sandbox create hcs-auth --clone --enter
```

A Clone starts with the selected branch and tags, **not uncommitted edits**.
It needs a branch with a commit and a configured Git name and email. The
Sandbox gets its own branch with the same name. Have the Agent commit there.

Review each repository separately on the Host:

```sh
git fetch hcs-auth
git diff HEAD...hcs-auth/auth-check
```

To accept the reviewed commits when your branch can fast-forward:

```sh
git merge --ff-only hcs-auth/auth-check
```

To send more commits from the Host, use `git push hcs-auth auth-check`.
The Agent can integrate `host/auth-check` without its checked-out branch
moving underneath it. **Omitting the branch pushes all local branches.**

## Worktree for a parallel task

```sh
zep-dev sandbox create hcs-auth --worktree --worktree ../energy-workbench-server --enter
```

Each repository gets a local branch named `hcs-auth`. A new branch starts at
the selected commit. An existing branch keeps its tip and must not be checked
out elsewhere. Open the managed checkout on the Host to see uncommitted edits:

```text
Host     ~/git/worktrees/hcs-auth/hosting-capacity-service
Sandbox  ~/git/hosting-capacity-service
```

Your original working files and index stay separate. Commits appear on the
Host immediately. Before committing, run `git var GIT_AUTHOR_IDENT` inside the
Worktree. Git reads shared repository configuration and any global configuration
you mount. zep-dev does not copy your identity into a Worktree.

**Worktrees separate files, not Git permissions.** The Agent can change shared
branches, tags, configuration and hooks. Use `--clone` for independent Git state.
Run worktree administration on the Host: `git worktree prune` inside the Sandbox
can remove registrations for other Host worktrees it cannot see. Do not unlock,
move or replace a managed Worktree while the Sandbox owns it.

## Bind to edit Host files directly

```sh
zep-dev sandbox create hcs-pair --bind --clone ../energy-workbench-server --enter
```

Here the Agent edits HCS directly but works on an independent Clone of EWB.

To share a whole directory of repositories and a separate scratch directory:

```sh
zep-dev sandbox create dev-sandbox --bind ~/git --bind ~/worktmp
```

A parent Bind covers all its children, regardless of argument order. Repeated
paths and symlink aliases share one mount. A Bind follows symlinks to the
requested directory and keeps its absolute Host path in the Sandbox and VM.
It never expands a subdirectory to the repository root. Paths cannot contain
`:`. Podman relabels the directory for shared SELinux access.

**A Bind exposes the entire directory read-write, including `.git`, ignored files
and local secrets.** The Agent can change scripts or hooks the Host later runs.
Only Clones and Worktrees check the first HTTP(S) fetch URL for `origin` for
credentials. Binds do not inspect Git configuration or scan files.

## Run an Agent

With the [Claude Code snapshot and LiteLLM provider](setup.md#litellm) configured,
run this **inside the Sandbox**:

```sh
ANTHROPIC_BASE_URL=https://litellm.int.neara.dev \
  ANTHROPIC_AUTH_TOKEN="${NEARA_HARNESS_API_KEY:?missing OpenShell provider}" \
  CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY=1 /opt/agents/bin/claude
```

## Another round

Reuse the Sandbox to keep its VM, build caches and working files. On the Host:

```sh
zep-dev sandbox list
zep-dev sandbox describe hcs-auth
zep-dev sandbox shell hcs-auth
```

Inside a Bind, `shell` preserves your current directory. From any checkout of a
selected Clone or Worktree's Host repository, it opens the corresponding checkout.
Otherwise you start in the Sandbox home. For [SSH or VS Code](setup.md#ssh-and-vs-code),
use `zep-dev sandbox ssh-config hcs-auth` to write and display the connection.

## If startup or a build fails

- `describe` shows the OpenShell phase and repository selection. When OpenShell
  reports `Ready`, check the separate VM result and Kind nodes. For a stopped
  Sandbox, `shell` prints the OpenShell command to start it.
- For a VM startup failure, inspect `~/.local/state/zep-dev/vm.log` **inside
  the Sandbox**. For a failed download, run
  `zep-dev sandbox denials hcs-auth --follow` on the Host while retrying.
  For authentication errors, check the
  [gateway's saved credentials](setup.md#github-and-nexus).

## If a clone fails

`create` tries the other repositories, keeps the Sandbox and skips `--enter`.
`describe` shows the selection, not which clones succeeded. Use `shell` to
inspect `~/git`. If the selected directory is missing, the shell warns and
starts in the Sandbox home. A missing or incomplete Clone can block **all**
fetches during cleanup. Recover work from each repository before discarding it.

## Reach another host

When the Agent needs a host the Sandbox policy does not allow, find it in the denials,
then allow it for every Sandbox. Running Sandboxes can reach it within about ten seconds.

```sh
zep-dev sandbox denials hcs-auth
zep-dev sandbox endpoints allow foo.example bar.example:8443   # port 443 by default
zep-dev sandbox endpoints list
zep-dev sandbox endpoints remove bar.example:8443
```

Access is read-only, like the packaged hosts: downloads work, uploads are refused.
The OpenShell gateway refuses an endpoint that conflicts with one already attached
to a Sandbox. Allowing a listed endpoint or removing an unlisted one changes nothing.

The gateway keeps the list, so a recreated gateway loses it. Propose hosts every Sandbox
needs for [policy.yaml](../../src/zep_dev/resources/agent_sandboxes/policy.yaml) instead.

## Cleanup

Stop writers first. On the Host, `zep-dev sandbox destroy hcs-auth` checks for
unfinished work, fetches Clone branches and deletes the Sandbox and VM.

- **Clone:** a dirty checkout, detached HEAD, stash or failed fetch blocks
  deletion. The Host keeps the remote and remote-tracking refs. **Before reusing
  the Sandbox name**, merge commits you want to retain or give them a local
  branch. A later fetch can replace `hcs-auth/auth-check` with a different tip.
- **Worktree:** a dirty checkout or detached HEAD blocks deletion. After deleting
  the Sandbox, zep-dev removes the managed checkout. Host branches and shared
  stashes remain. Recreate with the same name to resume on that branch.
- **Bind:** no checks or fetching. The Host keeps the directory and all edits.

Ignored files in Clones and managed Worktrees are disposable. Copy out anything
you need from repositories created independently inside the Sandbox.
**`--discard` skips fetching and deletes unfinished work, including uncommitted
Host files in managed Worktrees. There is no prompt.** It does not override
Worktree ownership checks.

If provisioning or cleanup stops partway through, run `zep-dev sandbox destroy NAME`
again to clean up recorded Worktrees even when no Sandbox exists. If ownership
cannot be verified, inspect `git worktree list --porcelain` on the Host first.
