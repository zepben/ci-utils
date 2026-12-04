# Bounded context: Development Environments

Ubiquitous language: [language.md](language.md).
Code: `src/zep_dev/development_environments/`.
Tests: `tests/development_environments/`. Repository automation belongs to the
separate [CI bounded context](../ci/context.md).

## Purpose

Describe a coherent Zepben system once, supply machine-specific details separately,
and create, reuse, inspect and destroy named local Kubernetes Environments from it,
so integration defects are found before staging.

| Document | Question it answers | Shared between developers and CI? |
| --- | --- | --- |
| Distribution | What charts make up the system? | Yes |
| Template | How are they deployed and configured? | Yes |
| Bindings | Where do inputs live on this machine? | No |

Not in scope: application integration tests (application teams own them),
production deployment, CI job selection, and checking that selected charts work
together.

## Context map and external relationships

This table includes external systems and consumers, not only bounded contexts.
Upstream and downstream describe contract direction: we conform to upstream
contracts, and downstream consumers depend on ours. Only CI is another bounded
context identified here.

| Context, dependency or consumer | Direction | Relationship |
| --- | --- | --- |
| Kind, kubectl, Helm, Terraform, Podman/Docker, GHCR/OCI, GitHub API and Actions, and application Kind wrappers | Upstream | Integrations translate between the Environment model and these tools' commands and formats, keeping tool details out of the model. |
| Application teams' integration tests, CI jobs | Downstream | Consume `environment describe` JSON and the kubeconfig path (see Contracts and limits). |
| [CI](../ci/context.md) (`zep-dev ci ...`) | Separate bounded context | Owns repository checks and maintenance. Neither context imports the other; both may use shared infrastructure. |
| Chart commands (`zep-dev chart ...`), tool installation | Outside both bounded contexts | Must not import this package. In chart commands, "chart" means a directory under a Helm directory. |

## Rules

Behavior that must survive a change. Rules about field validity are not repeated
here: read `EnvironmentTemplate.valid_references` and `templates.validate_distribution`
for Template and Distribution cross-references, `distributions.ChartLocator` (a
Locator has exactly one field), `documents.UniqueKeyLoader` (duplicate YAML keys are
rejected) and `local_inputs.py` for Bindings.

**Identity and targeting** (tests: `test_target.py`, `test_kind_targeting.py`,
`test_terraform_targeting.py`)

- An Environment is identified by its name alone. A name is validated before any path
  is derived from it.
- Every call that acts on an Environment's cluster or files (Kind, kubectl, Helm,
  Terraform) targets it explicitly. Inherited Kubernetes and Helm context cannot
  redirect it (`target.kubernetes_environment`).
- A cached source repository is validated against its locally stored
  `remote.origin.url`, not the transport-expanded URL (`GitCache.ensure_repo`,
  `test_git_cache.py`). The caller supplies Git credentials and URL rewrites;
  zep-dev does not change Git configuration. CI can route the stored SSH URL
  through authenticated HTTPS without changing repository identity. GitHub API
  requests separately require `GH_TOKEN`; the same token can supply both, with
  repository read access and Actions write access when a chart build is dispatched.
- Terraform runs with a fixed set of environment variables, a temporary `HOME` and
  temporary Terraform configuration (`terraform.terraform_environment`). The only
  credential passed through is `SSH_AUTH_SOCK`, when it is set, so Terraform can
  fetch Kind wrappers with a `git::ssh` source. Providers are cached under
  `${XDG_CACHE_HOME:-~/.cache}/zep-dev/terraform-plugins`; the runtime root's lock
  file lives in the operational directory, so provider versions are fixed per
  Environment.
- A supporting service uses the Environment namespace unless it names another
  (`ExecutionTarget.namespace_for`).
- Different names never share a cluster, namespace or files.

**Creation, reuse and failure** (tests: `test_lifecycle_policy.py`,
`test_lifecycle_composition.py`, `test_provisioning_composition.py`,
`test_kind_targeting.py`, `test_kind_host_limits.py`, `test_secrets.py`,
`test_git_cache.py`, `test_local_charts.py`, `test_images.py`, `test_image_warm_up.py`)

- Preflight resolves and validates everything before the cluster or operational
  directory changes.
- Kind nodes share the host kernel, so preflight first refuses a Linux host whose
  `fs.inotify.max_user_watches` or `max_user_instances` is below Kind's documented
  minimums (524288 and 512), for creation and reuse alike. Below them kube-proxy
  and other pods crash-loop with "too many open files". The error gives the
  `/etc/sysctl.d` file that raises them persistently, and never suggests lowering a
  value. zep-dev cannot raise the limits itself; that requires root permissions.
- Creation refuses an existing cluster unless reuse is requested. A stale operational
  directory is removed first, and a cleanup failure stops creation.
- Every Kind node, control plane included, mounts the registry configuration
  read-only as kubelet's `/var/lib/kubelet/config.json`, so pods pull images with
  the caller's credentials instead of anonymously. Preflight refuses creation when
  no registry configuration exists. Reuse refuses a cluster whose nodes lack the
  mounts the Template and registry configuration require.
- Creation never starts a chart or image build. A missing source chart or Local image
  is refused before any change.
- Supporting services run in Template order, with no dependency graph. Runtime
  resources are applied before application manifests and charts.
- Creation selects the nodes workloads run on once, from Kind's topology
  (`kind.workload_nodes`): the workers, or the control-plane nodes of a cluster
  without workers. Image archives (Local images, `--image-archive`) and image
  warm-up both use that selection, as explicit node names; `images load` selects
  the same way. An empty selection never means every node.
- Before supporting services, creation pulls every image the Environment needs onto
  each selected node, so no Helm or CNPG readiness wait includes a pull
  (`image_warm_up.warm_up_images`). The images are those the selected charts and Helm
  services render (`helm template`, with the arguments install uses), and every
  `image` string under the Template's `services` and `applications`, which covers
  CNPG image catalogs and images an Application starts at runtime.
- The warm-up is a DaemonSet pinned to the selected nodes. It tolerates every
  taint, because a new cluster's nodes are tainted until they are ready and that
  must not decide which nodes are warmed. Each image is an image volume, so the
  kubelet pulls it with the node's credentials. The warm-up completes when every
  selected node has a ready Pod. Each attempt first deletes any earlier one, so
  Pods and events an earlier attempt left are never read as this one's.
- Failed pulls are read from the warm-up Pods' Warning events, not their waiting
  state, which shows only the last of several failures. A pull retrying cannot fix
  fails creation at once: a malformed reference, `code = NotFound`, or Docker Hub's
  `pull access denied`. Other failures are retried for 30 minutes; the error then
  names the nodes without a ready Pod. Each observation is a bounded request. The
  DaemonSet is deleted on success and kept on failure.
- A CNPG database service names its PostgreSQL image in `image_catalog`. Without
  it the operator would choose an image built into its own version, which no
  document names, so creation could not pull it early.
- Every selected chart whose revision has a Kind wrapper gets it applied, with the
  Application's `databases` connections, which may be none. For `local: true` the
  revision is the chart's checkout. For other Locators it is the commit recorded in
  the published chart's `zepben.com/source-commit` annotation, which Terraform
  fetches with a `git::` source. A wrapper applies a runtime contract, so a published
  chart without `zepben.com/runtime-contract-ref`, or without its source commit, is
  treated as having no wrapper and its repository is not fetched. Preflight refuses
  `databases` declared for an Application whose wrapper cannot be located, and a
  commit that is not on a branch or tag.
- On reuse, a supporting Helm release that is absent or `uninstalled` is installed, one
  that is `deployed` is not reinstalled, and any other status is an error.
- A failure after creation begins keeps the partial Environment.

**Destroy** (tests: `test_lifecycle_policy.py`)

- Destroy needs only the name. It removes the operational directory and keeps bound
  inputs, the Template and the Distribution. If cluster deletion fails, the directory
  stays.
- Regenerating Terraform configuration never deletes runtime state.

**Bindings and secrets**

- Bindings never hold application secret values. A secret source names exactly one of
  `env` or `file`, and is read when the Secret is created.
- Every declared input has a consumer: a mount is used by `cluster.mounts`, a
  repository by a supporting service's Argo integration. Only inputs a Template
  requires are resolved (tests: `test_templates.py`, `test_local_inputs.py`).

**Dependency rules** (tests: `tests/test_architecture.py`)

- Code outside the CLI modules does not import Click or CLI modules.
- Configuration modules (`templates`, `bindings`, `names`, `services`,
  `distributions`) read no files, run no commands and make no network requests.
- Integrations do not import `lifecycle` or CLI code.
- Nothing outside this package imports it, except `zep_dev/cli.py`, which registers its
  commands.
- Kubernetes observation does not depend on image warm-up policy. Archive operations
  do not depend on warm-up or chart rendering.

Workflows call configuration and integrations. Integrations may use configuration
and each other. The CLI parses arguments and calls workflows or integrations.

**Failures** (tests: `tests/cli/test_errors.py`)

- A condition the user can act on raises `zep_dev.errors.ZepDevError`: a refused
  state, a missing prerequisite, a chart or credential that is not there. An invalid
  document raises `ValueError` (pydantic's `ValidationError` is one). Unexpected tool
  output raises `RuntimeError`, because a traceback is the right report for a bug.
- The root CLI group reports `ZepDevError`, `ValueError` and a failed command as one
  `Error:` line on stderr with exit code 1, and keeps the traceback behind `-v`.

**Typing** (tests: `tests/test_architecture.py`)

- A wildcard `match` case only calls `assert_never`, so mypy reports a kind left
  unhandled.
- Behavior that depends on the kind of supporting service or chart reference is
  chosen with a `match` that names every kind. `isinstance` on either only filters.

## Contracts and limits

User-visible promises that a change must not break:

- `environment kubeconfig <name>` prints only the absolute kubeconfig path to stdout,
  regenerating a missing file at the conventional location. Diagnostics go to stderr.
- `environment describe <name>` prints one JSON document: `name`,
  `kubernetes: {kubeconfig, context, namespace}`, and `addresses` keyed by
  namespace, Service and Service port name (the port number when unnamed). It does
  not check readiness. Every Kind-published TCP port whose nodePort a Service port
  in any namespace owns is listed, when the Service has
  `externalTrafficPolicy: Cluster` and the port is bound on IPv4 loopback or
  wildcard (reported as `127.0.0.1`). Other published ports are omitted with a logged
  warning, and distinct addresses for one Service port are an error. A failure
  prints no partial JSON (tests: `test_discovery.py`).
- `environment list` prints the sorted names of live zep-dev Kind clusters. It does
  not inspect operational directories, and a listed cluster may be partial.
- Creation succeeding means required provisioning and readiness checks completed. It
  does not mean application tests ran or passed.

Limits and their reasons:

- There is no saved lifecycle status. "Partial" and "ready" are observations. A saved
  operational directory cannot recover the original Template, resolved charts or
  input values.
- No lock protects concurrent changes to one Environment. Different names are
  isolated, but host ports, shared writable inputs and the shared Terraform plugin
  cache can still conflict.
- Reuse is not reconciliation. Editing a Template alone changes nothing. Missing
  Terraform runtime state does not prove its resources are gone: a fresh apply is
  attempted, and lost state cannot be reconstructed.
- A Distribution build only shows charts were available at that time. A pull request
  or branch can advance before creation, which resolves again and may select a chart
  that is not yet available. A missing version-selected chart is an error, because a
  version cannot trigger a build.
- For `local: true`, build and create from the chart's checkout. Uncommitted changes
  share a chart version, so rebuild after editing. A Local image's tag follows its
  content: a rebuild that changes the image rolls the Application out, and one that
  does not leaves it running. Charts annotated
  `zepben.com/publish-with-application-image: "true"` get a Local image tagged
  `local-<first 12 hex of the image ID>`, written into the package's `image.tag`,
  with one image archive saved next to each chart package.
- Local image builds pass build secrets `npm`, `maven` and `nuget` from `~/.npmrc`,
  `~/.m2/settings.xml` and `~/.nuget/NuGet/NuGet.Config`, respectively, only when each
  file exists. This follows the release build convention.
- Argo repository integration needs a Kind worker node, because repo-server is
  scheduled away from control-plane nodes. It mounts the checkout read-only and
  registers the repository. It creates no Argo Applications.
- A Kind wrapper's required `databases` keys are checked by Terraform at apply time,
  after the cluster and supporting services exist. Preflight does not read the
  wrapper's variables.
- Database connections are passed as a sensitive `databases` map to the
  application's Kind wrapper. Application resources use the Environment namespace
  even when the database service uses another. Runtime contracts cannot be applied
  directly; only their Kind wrappers can.
- `environment describe` assumes the caller shares the container host's loopback
  network. Remote-runtime address translation is unsupported.
- Images no rendered manifest or Template value names, such as those Argo CD
  deploys or a raw service's manifests create, are not pulled early. They are
  pulled during provisioning, inside the readiness waits.
- Image volumes need a Kubernetes version that enables them by default. The node
  image of zep-dev's managed Kind version (v1.36.1) does. A Template that pins an
  older node image may not.

## Creation flow

1. `cli.py` parses arguments and calls `lifecycle.create_environment()`.
2. Preflight loads and validates the documents, resolves inputs and generated
   resources, and checks that the selected charts and Local images are available.
   Last, it renders the charts to list the images the Environment needs. The
   cluster and operational directory remain unchanged.
3. Preflight returns a creation plan: resolved inputs, execution target, chart
   references and provisioning data.
4. Creation checks whether the cluster exists and applies the create or
   explicit-reuse rules.
5. Provisioning uses the same plan to load image archives, create the namespace
   and storage classes, warm up images, and apply supporting services, secrets,
   runtime resources, application manifests and application charts, in that order.

Resolving once, in the plan, stops Locators and inputs from being resolved
differently during provisioning. A failure after a change begins keeps the partial
work for inspection or retry. Distribution build is independent of Environment
creation and lives in `chart_sources.py`.

## Module map

| Module | Owns |
| --- | --- |
| `names.py` | Environment, Kubernetes and Helm release name rules |
| `templates.py`, `services.py` | Template and supporting-service schemas, cross-reference rules |
| `distributions.py` | Distribution schema, Locators |
| `bindings.py` | Bindings schema |
| `chart_sources.py` | Locator resolution, OCI checks, Kind wrapper location, Distribution build (and a generic Git cache) |
| `lifecycle.py` | Preflight, creation plan, create, reuse, destroy, list, kubeconfig |
| `target.py` | Execution target, operational directory paths, child process environment |
| `local_inputs.py` | Bindings discovery, resolving host inputs |
| `local_charts.py` | Packaging working-tree charts and building their Local images for `local: true` |
| `kind.py`, `kubernetes.py`, `helm.py`, `terraform.py` | Tool commands and generated resources |
| `cnpg.py`, `argo.py`, `supporting.py`, `manifests.py` | Supporting-service integrations and application manifests |
| `secrets.py` | Environment-targeted Secret operations |
| `image_warm_up.py` | Required-image discovery during preflight; image warm-up and its completion and failure policy during provisioning |
| `images.py` | Listing cluster images and loading or exporting image archives |
| `discovery.py`, `diagnostics.py` | Describing a live Environment (`environment describe`), failure diagnostics |
| `cli.py` | Arguments, calling workflows, output |
| `documents.py`, `registry_config.py` | Duplicate-safe YAML loading, registry authentication configuration |

Generated payload types live with their integration. A database service's provider
module supplies its in-cluster address as `kubernetes.ServiceAddress`.

Outside the package: `ci/` (the separate CI context); `infrastructure/` (shared
command execution, managed tools, registry discovery and GitHub integration);
`charts/` (shared chart metadata, versioning, runtime-contract references and chart
helpers). `commands/chart/`, `commands/runtime_contract/` and `commands/tools/`
retain the existing command implementations. The standalone CI Secret-file
schema lives with its consumer in `secrets.py`.

## Tests

Tests are grouped by what they isolate:

- **Configuration:** the model's rules, with no cluster.
- **Tool adapters:** commands and generated resources, with the command boundary
  replaced.
- **Lifecycle policy** (`test_lifecycle_policy.py`): sequencing and failure rules, with
  integration functions replaced.
- **Composition** (`test_*_composition.py`): configuration and integrations working
  together, with only command and network boundaries replaced.

Tests stub cluster and network boundaries. They do not establish compatibility with
live tools or with Kind wrappers.

## Adding service kinds

- **Supporting service:** add its schema to `SupportingService`, implement its
  integration, and add a case in `lifecycle.provision_services`.
- **Database service:** add a schema with `database`, `databases`, `owner` and
  `password` to `DatabaseService`; implement provisioning and its address; add
  cases in `EnvironmentTemplate.database_service`, `terraform.database_address`
  and `lifecycle.provision_services`. mypy reports missing cases.
