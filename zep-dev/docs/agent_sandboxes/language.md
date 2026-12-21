# Ubiquitous language: Agent Sandboxes

Use these terms in identifiers, test names, errors and documentation within the
[Agent Sandboxes bounded context](context.md). Capitalised terms without a prefix
belong to this context. Keep OpenShell's terms distinct from our own.

## Participants and isolation

| Term | Meaning | Code or contract |
| --- | --- | --- |
| **Developer** | The person who manages Sandboxes, grants access and reviews and publishes the Agent's work. | `zep-dev sandbox` |
| **Agent** | A program acting for a language model. It edits, tests and commits inside a Sandbox. | Claude Code, opencode |
| **Host** | The environment where the Developer runs zep-dev and Git outside the Sandbox. | dev-env, distinct from the Podman host in [setup](setup.md#host) |
| **Sandbox** | A named, isolated environment in which an Agent works, with a private VM and zero or more Clones, Binds and Worktrees. | `SandboxName`, one OpenShell sandbox on zep-dev's gateway |

Lowercase “sandbox” on its own means sandboxing in general (seccomp, Landlock,
virtiofsd's `--sandbox` flag), never a Sandbox.

## Repositories

| Term | Meaning | Code or contract |
| --- | --- | --- |
| **Host repository** | A Git repository on the Host. Its resolved Git common directory identifies it across all its worktrees. | `HostRepository.common_dir`, `repositories.find_common_dir` |
| **Sandbox repository** | An independent Git repository inside a Sandbox, with its own branches, index and working tree. | `~/git/<name>`, `repositories.sandbox_repository_name` |
| **Repository selection** | The Host repositories the Developer selects at creation and whether to clone, bind or create a Worktree for each. The selection is fixed for the lifetime of the Sandbox. | `CreationPlan.clones`, `CreationPlan.binds`, `CreationPlan.worktree_plans`, `RepositorySelection`, `repositories.recorded` |
| **Clone** | Create an independent Sandbox repository from the selected Host branch and tags, without working-tree changes. | `repositories.clone`, `sandbox create --clone` |
| **Bind** | Mount a specific Host working tree read-write in the Sandbox, including `.git`. It remains a Host working tree, not an independent Sandbox repository. | `Bind`, `repositories.resolve_bind`, `sandbox create --bind` |
| **Worktree** | A linked Git working tree created on the Host for a Sandbox. Its files, HEAD and index are separate; Git objects, refs, configuration and hooks are shared. The Sandbox owns the checkout, not the branch. | `Worktree`, `worktrees.py`, `sandbox create --worktree` |

Git terms retain their Git meanings, including worktree, common directory, branch,
remote, remote-tracking ref, refspec, push and fetch. Destroying a Sandbox leaves its Git remote
and fetched branches on the Host.

## Sandbox configuration

| Term | Meaning | Code or contract |
| --- | --- | --- |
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
| **OpenShell gateway** | Holds OpenShell provider credentials, OpenShell policies and OpenShell sandbox records. Runs in dev-env. |
| **OpenShell supervisor** | The process in each OpenShell sandbox that allows or denies outbound connections. |
| **OpenShell provider** | A credential kept by the OpenShell gateway. The OpenShell sandbox sees a placeholder, which is replaced on allowed connections. |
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
| **dev-env** | The Developer's development container. |
| **harness** | The Host tool used to register the LiteLLM provider's offline session. Not needed inside a Sandbox. |
| **GHCR**, **Nexus** | Registries accessed through OpenShell providers. |
| **Environment**, **Template** | Terms of the [Development Environments bounded context](../development_environments/language.md). This context never creates or reads one; Agents create Environments inside a Sandbox with zep-dev, unchanged. |
