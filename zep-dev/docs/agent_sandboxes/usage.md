# Agent Sandboxes

[One-time setup](setup.md). Each Sandbox has independent Git repositories and a private Podman VM for builds and Kind.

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

Select all repositories at creation. To change the selection, create a new Sandbox.
You can still exchange commits and create branches in the existing repositories.

`exit` returns to dev-env. Review and merge each repo separately.

```sh
git fetch hcs-auth
git diff HEAD...hcs-auth/auth-check
```

```sh
# dev-env: accept the reviewed commits
git merge --ff-only hcs-auth/auth-check
```

## Another round

```sh
zep-dev sandbox shell hcs-auth
```

Run it from a selected Host repository to enter the corresponding Sandbox repository. To send new commits from the Host, use `git push hcs-auth auth-check`. The Agent integrates `host/auth-check`. **Omitting the branch pushes all local branches.**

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
It checks every selected repository, fetches all local branches, then deletes the
Sandbox and VM. Uncommitted changes, detached HEADs, stashes or failed fetches
block destruction. Ignored files are lost. The remotes stay on the Host.

**`--discard` deletes the entire Sandbox without checking for unfinished work or
fetching. There is no prompt.** Work held only in the Sandbox is lost.
