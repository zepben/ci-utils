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
harness run --via-proxy claudecode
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

Repeat either option for more repositories. Without a path, each selects the
working tree containing the current directory. Both appear under `~/git/<name>`
in the Sandbox. Names must be unique. A Bind requires a real `.git` directory,
not a linked worktree. The resolved path must refer to the same directory on
the Podman host as in dev-env. Podman relabels the Host tree for shared SELinux
access. Virtual environments and caches with absolute Host paths may need rebuilding.

## Another round

```sh
zep-dev sandbox shell hcs-auth
```

Run it from a bound working tree or a Clone's Host repository to enter the
corresponding directory. A Bind already shares the Host's files and Git history.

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

## Cleanup

Stop writers first. From dev-env, run `zep-dev sandbox destroy hcs-auth`.
It checks every Clone, fetches all its local branches, then deletes the
Sandbox and VM. Uncommitted changes, detached HEADs, stashes or failed fetches
in Clones block destruction. Ignored files in Clones are lost. The remotes stay on the Host.
Binds are unmounted without fetching. Their files and Git changes stay on the Host.

**`--discard` deletes the entire Sandbox without checking for unfinished work or
fetching. There is no prompt.** Work held only in the Sandbox is lost.
