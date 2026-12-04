# Bounded context: CI

Code: `src/zep_dev/ci/`. Tests: `tests/ci/`.
Ubiquitous language: [language.md](language.md).

## Purpose and scope

Provide reusable repository checks and maintenance operations that behave
consistently when invoked locally or by CI. CI names the responsibility, not a
requirement to run on a CI runner.

Reusable behaviour moves out of Bash, workflow YAML and pipeline images into
independently testable Python. See
[RFC 0007: CI stack improvements](https://github.com/zepben/deployments/blob/main/docs/rfcs/0007-ci-stack-improvements/README.md).

## Context map and external relationships

This table includes callers and technical dependencies, not only bounded contexts.
Only Development Environments is another bounded context identified here.

| Context, dependency or caller | Relationship | Responsibility |
| --- | --- | --- |
| GitHub workflows | Callers | Call operations; decide when and where work runs, and supply permissions, credentials and job dependencies. |
| Repository Makefiles | Callers | Provide consistent project entrypoints and compose project-specific tasks, calling the same operations locally and in CI. |
| Project tools (Maven, npm, dotnet and others) | External dependencies | Own ecosystem-specific work. CI operations may call them rather than reimplement them. |
| Git, GitHub and other external services | External dependencies | Supply history, metadata and external effects through their commands and APIs. |
| Pipeline images | Execution infrastructure | Supply execution environments and caches, rather than own repository-maintenance policy. |
| [Development Environments](../development_environments/context.md) | Separate bounded context | Neither context imports the other; both may use shared infrastructure. |

Chart commands and tool installation remain outside this package. Preserve their
shared chart-artifact and tool contracts.

## Rules and structure

Dependency rules are enforced by `tests/test_architecture.py`:

- The CLI parses arguments, calls operations and reports results. Non-CLI modules
  do not import Click or CLI modules.
- The package is private. The root `zep_dev.cli` may import `ci.cli` to register
  commands; other code, including shared infrastructure, must not import it.
- CI does not import Development Environments.

Keep each capability's behaviour callable without Click. Pure rules should be
functions testable without Git, network access or installed project tools.
Document each operation's prerequisites and effects; running locally does not
implicitly make an operation read-only.

| Location | Owns |
| --- | --- |
| `ci/cli.py` | Command registration, arguments and output |
| `ci/snapshot_history.py` | Snapshot publication ranges |
| `ci/news.py` | NEWS generation and shared publication helpers |
| `ci/announcements.py` | Announcement preparation and delivery |
| `ci/slack.py` | Slack authentication and message posting |
| `infrastructure/` (outside the context) | Shared GitHub client, command execution, managed-tool support and registry discovery |

Add capability-named modules as behaviour is added. Keep related rules and
orchestration together. Extract helpers or adapters when there is a clear
responsibility or actual reuse, not to populate predetermined layers.

## Snapshot publications

- NEWS and announcements use the same first-parent range: after the preceding
  snapshot tag through `snapshot/v<version>`, inclusive. Without a preceding tag,
  the range extends to the root.
- Complete history and snapshot tags are required. Missing publication tags and
  ranges above the default 100-commit limit are rejected, never truncated.
- Workflows prepare the checkout and tags, write NEWS before the version bump,
  and announce after its successful push.
- All announcements are prepared before posting. Breaking changes precede the
  backlog update. Posting stops on failure; retries may duplicate messages.
- `ci announce` requires at least one nonempty channel and changes no files.
  `--dry-run` prints messages without posting. PR lookup uses `GH_TOKEN`;
  `SLACK_BOT_TOKEN` is needed only when posting.

Tests: [snapshot history](../../tests/ci/test_snapshot_history.py) and
[announcements](../../tests/ci/test_announcements.py).

## Tests

Group tests by capability under `tests/ci/`. Test pure rules directly, replace
command and network boundaries for integration behaviour, and invoke the CLI when
arguments, output or error handling are the subject. Apply CLI fixtures only where
needed. Split test files when that makes them easier to navigate.

When adding a capability, add its code and tests, document its command contract,
and extend this module map and the glossary only with concepts it introduces.
