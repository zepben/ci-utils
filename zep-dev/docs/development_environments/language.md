# Ubiquitous language: Development Environments

These terms apply inside the [Development Environments bounded context](context.md),
implemented in [development_environments/](../../src/zep_dev/development_environments/).
Use them consistently in identifiers, test names, error messages and documentation.

Capitalisation distinguishes an **Environment**, a local system instance, from a
**process environment**, the set of environment variables given to a child process.

| Term | Meaning | Code |
| --- | --- | --- |
| **Environment** | A named local instance: a Kind cluster and the files the tool keeps for it. Identified by its name alone. It can be partly created. | Policy in `lifecycle.py`. Name rules in `names.EnvironmentName`. |
| **Environment Template** (Template) | A reusable document that describes an Environment: its cluster, supporting services, application configuration and required inputs. Its `metadata.name` names the Environment. | `templates.EnvironmentTemplate` |
| **Distribution** | A named selection of application charts, with one Locator per chart. It can be built without creating an Environment. | `distributions.Distribution` |
| **Locator** | How a Distribution selects one chart: a published version, a pull request, a branch, a commit, or `local: true`. | `distributions.ChartLocator` (`VersionLocator`, `PullRequestLocator`, `BranchLocator`, `CommitLocator`, `LocalLocator`) |
| **Chart reference** | A Locator after resolution: a concrete chart name and version, plus the commit for source Locators. Resolution does not check that the chart exists. | `chart_sources.ChartRef` (`VersionChartRef`, `SourceChartRef`, `local_charts.LocalChartRef`) |
| **Local image** | The application image built from the checkout of a `local: true` chart that publishes one. [Build and tagging rules](context.md#contracts-and-limits). | `local_charts.build_local_image`, `LocalChartRef.image`, `LocalChartRef.image_archive` |
| **Application** | One of the Zepben charts a Distribution can select: `ewb`, `eas`, `hcs`, `eas-web-client`, `metric-collector`. A Template configures an Application under `applications`. | `distributions.ChartName`, `templates.ApplicationConfig` |
| **Supporting service** | A facility an application or test needs, declared in a Template under `services`: a Helm release, a database service, or raw manifests. It is not a Kubernetes Service. Its key names its role in the Environment (`eas-db`); its `type` names how it is provisioned (`helm`, `cnpg`, `raw`). A chart is an Application or a supporting service by its role in the Environment, not by the team that built it. | `services.SupportingService` (`HelmService`, `RawService`, `DatabaseService`) |
| **Database service** | A supporting service that provides named databases and an in-cluster address. Applications refer to it through their `databases` entries. Today, this is a CNPG database cluster. | `services.DatabaseService` (`CnpgService`), `templates.EnvironmentTemplate.database_service`, `terraform.database_address` |
| **Bindings** | Machine-local references that supply the sources for a Template's inputs. They never hold application secret values. | `bindings.Bindings` |
| **Input** | A named requirement a Template declares and Bindings must supply: a mount, a repository (Git checkout) or a secret. | `templates.TemplateInputs` |
| **Secret source** | A Binding for one secret: an environment variable or a file containing `KEY=value` text. | `bindings.SecretSource` |
| **Execution target** | The addressing of an Environment, derived from its name: cluster `zep-dev-<name>`, context, namespace, kubeconfig and operational directory. Passed explicitly to every call that acts on an Environment's cluster or files. It is not the Environment itself. | `target.ExecutionTarget` |
| **Operational directory** | The files an Environment owns: its kubeconfig and Terraform roots and state, under `${XDG_STATE_HOME:-~/.local/state}/zep-dev/environments/<name>/`. Destroy removes it. Bound inputs are never removed. | `target.ExecutionTarget.directory` |
| **Address** | The `host:port` on which the caller reaches a Service port of an Environment: a Kind-published node port joined to the Service port that owns it. Not a Kubernetes Endpoint (a Pod address). | `discovery.Addresses` |
| **Preflight** | Everything that is loaded, validated and resolved before the cluster or operational directory changes. | `lifecycle.preflight` |
| **Creation plan** | The result of preflight: Template, resolved inputs, execution target, chart references and provisioning data. Resolved once. Provisioning only consumes it. | `lifecycle.CreationPlan` |
| **Provisioning** | Applying the resolved creation plan to an Environment. See [creation flow](context.md#creation-flow). | `lifecycle.create_environment` |
| **Image warm-up** | Pulling the required images onto cluster nodes before provisioning waits for readiness. See [creation flow](context.md#creation-flow). | `image_warm_up.warm_up_images`, `image_warm_up.resolve_image_refs`, `CreationPlan.image_refs` |
| **Registry configuration** | The caller's container registry authentication file: the first of `~/.config/containers/auth.json` and `~/.docker/config.json` that exists. It supplies registry credentials for image pull Secrets and Argo OCI repositories, and every Kind node's kubelet pulls images with it. | `secrets.registry_config_path`, `kind.registry_config_mount` |
| **Kind wrapper** | The Terraform module at `helm/charts/<app>/kind-runtime-contract` in an Application's repository. It supplies the Environment namespace, database connections and test settings to the Application's runtime contract. | `chart_sources.ChartResolver.kind_wrapper`, `terraform.RuntimeApplication.module` |
| **Runtime resources** | The Kubernetes resources an Application's Kind wrapper creates. | `terraform.RuntimeApplication`, `terraform.apply_runtime` |

## External terms

These come from outside this repository. Do not rename them.

| Term | Origin |
| --- | --- |
| **Distribution** | The concept in the deployments wiki ("Distribution Concept to Assist Integration Testing"). |
| **EWB**, **EAS**, **HCS**, **web client** | Zepben applications. Chart names `ewb`, `eas`, `hcs`, `eas-web-client`, `metric-collector`. Source repositories in `chart_sources.REPOSITORIES`: `energy-workbench-server`, `evolve-app-server`, `hosting-capacity-service`, `evolve-web-app`. |
| **Runtime contract** | Terraform modules that create the Kubernetes objects, mostly Secrets and ConfigMaps, that an Application's chart expects by name. An Application keeps them in its own repository under `helm/charts/<app>/runtime-contract/`. |
| **Kind**, **Helm**, **kubectl**, **Terraform**, **CNPG**, **Argo CD** | Tool vocabulary. Kind cluster options, CNPG `spec` and Helm `values` pass through unmodelled. |
