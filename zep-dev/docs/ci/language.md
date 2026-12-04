# Ubiquitous language: CI

These terms apply inside `src/zep_dev/ci/`; see [context.md](context.md).
Use them consistently in identifiers, tests, errors and documentation. Add terms
as capabilities need them, rather than defining a model for future work.

| Term | Meaning | Code or contract |
| --- | --- | --- |
| **Operation** | Repository work callable independently of the CLI, locally or in CI. An operation may check inputs or change files and external state; its command documents which. | [Context rules](context.md#rules-and-structure) |
| **Published pull requests** | Merged PRs in the requested snapshot's commit range. | `announcements.fetch_published_pull_requests` |
| **Announcement** | Slack message content with an optional thread reply. | `announcements.Announcement` |
| **Breaking-change announcement** | One published PR's Breaking Changes, with its Upgrade notes in the thread. | `announcements.render_breaking_change_announcements` |
| **Backlog update** | One message listing all published PRs. | `announcements.render_backlog_update` |

Git commits, pull requests, snapshots and project-tool names retain their external
meanings. Development Environments terms belong to that context's
[glossary](../development_environments/language.md), not to every operation that happens to run in CI.
