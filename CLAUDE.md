# ci-utils

This repository holds `zep-dev` (local Kubernetes Environments, chart utilities
and repository CI operations) and `pipelines/` (pipeline images and scripts).
Everything below is about `zep-dev/`.

## Domain model

`zep-dev` uses a small subset of Domain-Driven Design to guide LLM-assisted
development: bounded contexts, context-specific ubiquitous language carried into
code and tests, explicit ownership, and enforced dependency boundaries.

Read the relevant bounded context and its ubiquitous language before changing
behaviour or naming things:

| Bounded context | Code | Rules and ownership | Ubiquitous language |
| --- | --- | --- | --- |
| Development Environments | [development_environments/](zep-dev/src/zep_dev/development_environments/) | [Bounded context](zep-dev/docs/development_environments/context.md) | [Ubiquitous language](zep-dev/docs/development_environments/language.md) |
| CI | [ci/](zep-dev/src/zep_dev/ci/) | [Bounded context](zep-dev/docs/ci/context.md) | [Ubiquitous language](zep-dev/docs/ci/language.md) |

- Neither context imports the other. Shared infrastructure does not import either.
  The root CLI imports their CLI modules to register commands. These boundaries
  are enforced by [test_architecture.py](zep-dev/tests/test_architecture.py).
- Chart commands and tool installation remain outside both contexts. Preserve
  their shared chart-artifact and tool contracts.
- Shared support is not another bounded context.
  [charts/](zep-dev/src/zep_dev/charts/) holds shared chart schemas and helpers;
  [infrastructure/](zep-dev/src/zep_dev/infrastructure/) holds execution and external integrations.
  Execution validates managed tools; tool support must not import execution or CLI code.
- [cli.py](zep-dev/src/zep_dev/cli.py) is the entrypoint;
  [errors.py](zep-dev/src/zep_dev/errors.py) defines expected failures.

## Rules for changes

- Use each bounded context's ubiquitous language in identifiers, test names, error
  messages and documentation. Test names state the rule they protect.
- Keep external terminology unchanged, including Distribution and application names
  such as EWB, EAS, HCS and web client.
- When a rule or term changes, make the smallest edit to the context document or
  ubiquitous language that keeps it true: delete or shorten false statements, and
  do not describe the implementation. Protect a rule with a validator or with an
  assertion in the existing test for that subject; read the test file and its
  conftest first, reuse their fixtures, and assert that faked calls happen.
  Do not edit changelog.md unless asked.
- Keep CLIs thin and behaviour callable without Click. Development Environments
  configuration does no I/O; its integrations never import lifecycle or CLI code.
- Add capability-named modules and tests. Do not introduce layers or generic task
  abstractions for hypothetical operations.
- Pass an explicit Environment target to every call that acts on its cluster or
  files (Kind, kubectl, Helm, Terraform). Never rely on the caller's Kubernetes context.

## Commands

From the repository root, with Python 3.12 or later:

```sh
make check-zep-dev test-zep-dev
git diff --check
```

User documentation: [README](zep-dev/README.md). Releases: [changelog](changelog.md).
