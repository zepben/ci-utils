# Agent Sandboxes

[One-time setup](setup.md). Each Sandbox has independent Git repositories and a private Podman VM for builds and Kind.

```sh
# dev-env, on branch auth-check
cd ~/git/hosting-capacity-service
zep-dev sandbox create hcs-auth --link --enter
```

`--link` sends the current branch and tags, **not uncommitted edits**. Add `--link ../energy-workbench-server` for a sibling repo.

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

## Another round

```sh
zep-dev sandbox shell hcs-auth
```

Run it from a linked Host repository to enter the corresponding Sandbox repository. To send new commits from the Host, use `git push hcs-auth auth-check`. The Agent integrates `host/auth-check`. **Omitting the branch pushes all local branches.**

## Cleanup

Stop writers first. From dev-env:

- `zep-dev sandbox unlink hcs-auth ../energy-workbench-server` removes only the energy-workbench-server repository from the Sandbox.
- `zep-dev sandbox destroy hcs-auth` deletes the Sandbox and VM.

Both commands fetch all local branches from the Sandbox repositories being removed. Uncommitted changes, detached HEADs, stashes or failed fetches block removal. Ignored files are lost. The remote stays on the Host.

**`--discard` deletes without checking for unfinished work or fetching. There is no prompt.** Work held only in the deleted repositories is lost. `unlink` still requires each selected repository to be linked.
