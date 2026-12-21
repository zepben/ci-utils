# Agent Sandboxes

[One-time setup](setup.md). Each Sandbox has a private Podman VM for builds and Kind.
Select all repositories at creation. To change the selection, create a new Sandbox.

## Clone for independent work

```sh
# dev-env, on branch auth-check
cd ~/git/hosting-capacity-service
zep-dev sandbox create hcs-auth --clone --enter
```

`--clone` sends the current branch and tags, **not uncommitted edits**. Add `--clone ../energy-workbench-server` for a sibling repo.

```sh
# Sandbox: have the Agent commit on auth-check
ANTHROPIC_BASE_URL=https://litellm.int.neara.dev \
  ANTHROPIC_AUTH_TOKEN="${NEARA_HARNESS_API_KEY:?missing OpenShell provider}" \
  CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY=1 /opt/agents/bin/claude
```

`exit` returns to dev-env. Review and merge each repo separately.

```sh
git fetch hcs-auth
git diff HEAD...hcs-auth/auth-check
```

```sh
# dev-env: accept the reviewed commits
git merge --ff-only hcs-auth/auth-check
```

## Worktree for a parallel task

```sh
# From ~/git/hosting-capacity-service
zep-dev sandbox create hcs-auth --worktree --enter
```

The Agent works in `~/git/hosting-capacity-service` in the Sandbox. Open
`~/git/worktrees/hcs-auth/hosting-capacity-service` on the Host to see the same
files, including uncommitted edits. Your original working files and index stay
separate. You see commits on `hcs-auth` immediately, without fetching.

`--worktree` creates the Sandbox-named branch from the selected commit, or
reuses the existing local branch without resetting it. Git refuses a branch
already checked out elsewhere. The Host path is `worktrees/<sandbox>/<repo>`
beside the main working tree. Use Git 2.48 or newer and make sure the Podman
host sees these paths as dev-env does.

Creating a Worktree does not require a Git identity. Before committing, run
`git var GIT_AUTHOR_IDENT` in the Sandbox Worktree to check which identity Git
will use. Git reads the shared repository config and any global config you mount;
zep-dev does not copy your Host identity or write to the mounted config.

**Worktrees separate files, not Git permissions.** The Agent can change shared
branches, tags, configuration and hooks. Use `--clone` for independent Git state.
Run worktree administration on the Host: `git worktree prune` inside the Sandbox
can remove registrations for other Host worktrees it cannot see. Do not unlock,
move or replace a managed Worktree while the Sandbox owns it.

```sh
# Select several repositories for the same task.
zep-dev sandbox create investigation --worktree --worktree ../energy-workbench-server --bind ../ci-utils
```

## Bind to edit Host files directly

```sh
# From the HCS working tree, share HCS and clone EWB independently.
zep-dev sandbox create hcs-pair --bind --clone ../energy-workbench-server --enter
```

**`--bind` grants write access to the entire Host working tree, including `.git`,
uncommitted changes and ignored files.** Edits, deletions and commits immediately
change the Host repository. The Agent can read local secrets and change hooks,
Git configuration or scripts the Host later runs. Use `--clone` instead if you
need to review changes before they reach the Host.

zep-dev rejects credentials in the first HTTP(S) fetch URL for `origin`. It does
not scan additional URLs, push URLs, other remotes or files for secrets.

Repeat any option for more repositories. Without a path, each selects the
working tree containing the current directory. Clones and Worktrees appear under
`~/git/<name>` in the Sandbox. A Bind appears at its Host path, so virtual
environments and other files that record absolute paths work on both sides.
Relative paths between a Bind and a Clone or Worktree, such as
`../evolve-web-app`, do not resolve. Clone and Worktree names must be unique.
A Bind requires a real `.git` directory, not a linked worktree, and a path
without `:`. The
resolved path must refer to the same directory on the Podman host as in dev-env.
Podman relabels the Host tree for shared SELinux access.

## Another round

```sh
zep-dev sandbox shell hcs-auth
```

Run it from a bound working tree or any checkout of a selected Clone or
Worktree's Host repository to enter the corresponding directory. A Bind already shares the Host's files and Git history.

For a Clone, send new commits from the Host with `git push hcs-auth auth-check`.
The Agent integrates `host/auth-check`. **Omitting the branch pushes all local branches.**

## If a clone fails

`create` tries the other repositories, keeps the Sandbox and skips `--enter`.
`zep-dev sandbox describe hcs-auth` shows the selection, not which clones succeeded.
Run `zep-dev sandbox shell hcs-auth` to inspect `~/git`. If the corresponding
Sandbox repository directory is missing, the shell warns and starts in HOME.

If a selected repository is missing or incomplete, normal destruction can fail
before fetching **any** branches. Recover your work from each repository first.
Then destroy the Sandbox and create it again.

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

Stop writers first. `zep-dev sandbox destroy hcs-auth` checks for unfinished
work and fetches Clone branches before deleting the Sandbox and VM.

- **Clone:** a dirty checkout, detached HEAD, stash or failed fetch blocks deletion.
  The Host keeps the remote and fetched branches.
- **Worktree:** a dirty checkout or detached HEAD blocks deletion. After deleting
  the Sandbox, zep-dev removes the managed checkout. Host branches and shared
  stashes remain. Recreate with the same name to resume on that branch.
- **Bind:** no checks or fetching. The Host keeps the working tree and all edits.

Ignored files in Clones and managed Worktrees are disposable. **`--discard` skips
fetching and deletes unfinished work, including uncommitted Host files in managed
Worktrees. There is no prompt.** It does not override Worktree ownership checks.

If `create` stops after the Worktrees exist, for example on Ctrl-C, the Sandbox may
not exist yet or its Clones may be incomplete. Destroy it and create it again.
If provisioning or cleanup stops partway through, run `zep-dev sandbox destroy NAME`
again to clean up recorded Worktrees even when no Sandbox exists. If ownership
cannot be verified, inspect `git worktree list --porcelain` on the Host first.
