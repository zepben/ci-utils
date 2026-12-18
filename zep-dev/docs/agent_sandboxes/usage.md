# Agent Sandboxes

[One-time setup](setup.md). Each Sandbox has its own Git copies and Podman VM for builds and Kind.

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

Run it from a linked repo to enter its copy. To send new host commits, use `git push hcs-auth auth-check`. The Agent integrates `host/auth-check`. **Omitting the branch pushes all local branches.**

## Cleanup

Stop writers first. From dev-env:

- `zep-dev sandbox unlink hcs-auth ../energy-workbench-server` removes just that copy.
- `zep-dev sandbox destroy hcs-auth` deletes the Sandbox and VM.

Both fetch all local branches first. Dirty copies, detached HEADs, stashes or failed fetches block removal. Ignored files are lost. The host remote stays.

**`--discard` skips recovery without prompting.**
