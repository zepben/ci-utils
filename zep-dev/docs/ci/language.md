# Ubiquitous language: CI

These terms apply inside the [CI bounded context](context.md), implemented in
[ci/](../../src/zep_dev/ci/). Use them consistently in identifiers, test names,
error messages and documentation. Add terms as capabilities need them, rather
than defining a model for future work.

| Term | Meaning | Code or contract |
| --- | --- | --- |
| **Operation** | Repository work callable independently of the CLI, locally or in CI. Its contract states its prerequisites and effects. | [Context rules](context.md#rules-and-structure) |
| **Published pull requests** | Merged PRs in the requested snapshot's commit range. | `announcements.fetch_published_pull_requests` |
| **Announcement** | Slack message content with an optional thread reply. | `announcements.Announcement` |
| **Breaking-change announcement** | One published PR's Breaking Changes, with its Upgrade notes in the thread. | `announcements.render_breaking_change_announcements` |
| **Backlog update** | One message listing all published PRs. | `announcements.render_backlog_update` |

Git commits, pull requests, snapshots and project-tool names retain their external
meanings. The [Development Environments ubiquitous language](../development_environments/language.md)
belongs to that bounded context; it does not apply to every operation that happens
to run in CI.
