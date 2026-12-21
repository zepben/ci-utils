# Ubiquitous language: Agent Sandboxes

Use these terms in identifiers, test names, errors and documentation within the
[Agent Sandboxes bounded context](context.md). Capitalised terms without a prefix
belong to this context. Keep OpenShell's terms distinct from our own.

## Participants and isolation

| Term | Meaning | Code or contract |
| --- | --- | --- |
| **Developer** | The person who manages Sandboxes, grants access and reviews and publishes the Agent's work. | `zep-dev sandbox` |
| **Agent** | A program the Developer runs inside a Sandbox to edit, test and commit code. | Claude Code, opencode |
| **Host** | The Linux workstation running zep-dev, Git, SSH, Podman and the OpenShell gateway. | [Host setup](setup.md#host) |
| **Sandbox** | A named, isolated environment in which an Agent works, with a private VM and zero or more Clones, Binds and Worktrees. | `SandboxName`, one OpenShell sandbox on zep-dev's gateway |

Lowercase “sandbox” on its own means sandboxing in general (seccomp, Landlock,
virtiofsd's `--sandbox` flag), never a Sandbox.

## Repositories

| Term | Meaning | Code or contract |
| --- | --- | --- |
| **Host repository** | A Git repository on the Host. Its resolved Git common directory identifies it across all its worktrees. | `HostRepository.common_dir`, `repositories.find_common_dir` |
| **Sandbox repository** | An independent Git repository inside a Sandbox. Worktrees and Binds share Host files instead. | `~/git/<name>`, `repositories.sandbox_repository_name` |
| **Repository selection** | The Host repositories selected for Clones and Worktrees and the directories selected for Binds at creation. The selection is fixed for the lifetime of the Sandbox. | `CreationPlan.clones`, `CreationPlan.binds`, `CreationPlan.worktree_plans`, `RepositorySelection`, `repositories.recorded` |
| **Clone** | A Sandbox repository initialised from the selected Host branch and tags, without working-tree changes. | `repositories.clone`, `sandbox create --clone` |
| **Bind** | An existing Host directory shared read-write at its resolved absolute path in the Sandbox and VM. It need not be a Git repository. | `Bind`, `repositories.resolve_bind`, `sandbox create --bind` |
| **Worktree** | A linked Git working tree created on the Host for a Sandbox. Its files, HEAD and index are separate; Git objects, refs, configuration and hooks are shared. The Sandbox owns the checkout, not the branch. | `Worktree`, `worktrees.py`, `sandbox create --worktree` |

Use **Worktree** for the checkout zep-dev manages and **worktree** for Git's
[general concept](https://git-scm.com/docs/git-worktree). A Worktree branch
is a local Host branch. A branch fetched from a Clone is a remote-tracking
ref on the Host. Both survive destruction, but a later fetch can move the ref.

## Sandbox configuration

| Term | Meaning | Code or contract |
| --- | --- | --- |
| **Preflight** | Checks the creation inputs and plans the work before zep-dev changes Host checkouts or creates a Sandbox. The gateway is already running. | `lifecycle.preflight`, `CreationPlan` |
| **Mount** | A Host file or directory shared read-only under the Sandbox home. Standard Mounts come from `sandboxes.yaml`; ad hoc Mounts come from `--mount`. Unlike an Agent snapshot, a Mount exposes the source itself. | `Mount`, `mounts.select_mounts` |
| **Operational directory** | Per-Sandbox Host state: the repository selection, SSH configuration when generated and any Agent snapshots. It does not contain the managed Worktrees. | `SandboxHostPaths`, `sandbox_host_paths` |
| **Sandbox spec** | The name, Sandbox image and VM memory fixed at creation. The Host records the repository selection separately. | `SandboxSpec` |
| **Agent snapshot** | A private copy of a Developer-selected standalone executable, mounted read-only for the life of one Sandbox. | `Agent`, `snapshot_agents`, `SandboxHostPaths.agents` |
| **Sandbox image** | The locally built container image that supplies the Agent mount point, tools and VM disk. The spec records its reference and immutable ID. | `SandboxImage`, `sandbox_image.resolve` |
| **Sandbox image contract** | The versioned agreement between the image and zep-dev about the user, paths and runtime the image supplies. | `SANDBOX_IMAGE_LABEL`, `SANDBOX_IMAGE_CONTRACT`, [Containerfile](../../../sandbox-image/Containerfile) |
| **Sandbox policy** | The OpenShell policy zep-dev applies at creation to restrict filesystem and network access. | `sandbox_policy.render` |

## Virtual machine

| Term | Meaning | Code or contract |
| --- | --- | --- |
| **VM** | The private virtual machine inside a Sandbox that runs Podman, and through it Kind and image builds. | `podman machine`, `VmMemory` |
| **VM disk** | The disk supplied by the Sandbox image from which the VM keeper initialises the VM. | `ZEP_DEV_VM_DISK` |
| **VM keeper** | The Sandbox's main process. It prepares trust and placeholder files, starts the VM and Kind nodes, and records the startup result. | [vm-keeper](../../src/zep_dev/resources/agent_sandboxes/vm-keeper), `VmStartupStatus` |

## OpenShell terms

These come from OpenShell. Do not rename them.

| Term | Meaning in OpenShell |
| --- | --- |
| **OpenShell sandbox** | The isolated container OpenShell runs. A Sandbox is built on exactly one, with the same name. |
| **OpenShell gateway** | Holds OpenShell provider credentials, OpenShell policies and OpenShell sandbox records. Runs on the Host and serves multiple Sandboxes. |
| **OpenShell supervisor** | The process in each OpenShell sandbox that allows or denies outbound connections. |
| **OpenShell provider** | A named set of credentials held by the gateway. The Sandbox receives placeholders. The proxy substitutes credentials on allowed requests. |
| **OpenShell policy**, with its **filesystem section** and **network section** | What an OpenShell sandbox may read, write and reach. The filesystem section is fixed at creation; the network section reloads. |
| **OpenShell provider profile** | The type of an OpenShell provider: its credential and the rules for the hosts it may be used with. zep-dev supplies read-only GitHub and Nexus profiles, each named by a hash of its content. OpenShell provider profiles and OpenShell providers named `zep-dev-…` belong to zep-dev. |
| **OpenShell driver config** | Settings passed to OpenShell's Podman driver, such as mounts and CDI devices. |

## Other external terms

These come from outside this repository. Do not rename them.

| Term | Origin |
| --- | --- |
| **podman machine**, **gvproxy**, **virtiofsd**, **QEMU** | Podman and virtualisation vocabulary. |
| **CDI**, **Landlock**, **KVM**, **seccomp** | Container and kernel vocabulary. |
| **Kind** | Tool vocabulary. The VM runs Kind clusters; this context does not manage them. |
| **harness** | The Host tool used to register the LiteLLM provider's offline session. Not needed inside a Sandbox. |
| **GHCR**, **Nexus** | Registries accessed through OpenShell providers. |
| **Environment**, **Template** | Terms of the [Development Environments bounded context](../development_environments/language.md). This context never creates or reads one; Agents create Environments inside a Sandbox with zep-dev, unchanged. |
