# Ubiquitous language: Agent Sandboxes

These terms apply inside the Agent Sandboxes bounded context. Use them
consistently in identifiers, test names, error messages and documentation.

Capitalised terms without a prefix belong to this context. Terms that start with
"OpenShell" belong to OpenShell: we conform to them and do not redefine them.
Lowercase "sandbox" on its own means sandboxing in general (seccomp, Landlock,
virtiofsd's `--sandbox` flag), never a Sandbox.

| Term | Meaning |
| --- | --- |
| **Sandbox** | A named, isolated place where an Agent works on a Developer's Checkouts: one OpenShell sandbox together with its Checkouts, Grant files and VM. Identified by its name alone, which is also its OpenShell sandbox name. Everything inside it counts as the Agent. |
| **Agent** | A program acting for a language model, such as Claude Code or opencode. It runs only inside a Sandbox. |
| **Developer** | The person who creates, describes and destroys Sandboxes from dev-env, chooses the credentials of OpenShell providers and makes every commit. |
| **Sandbox spec** | The settings a Sandbox is created with: its Checkouts, Base image and VM memory. Recorded in the OpenShell sandbox's environment. Changing any of them needs a new Sandbox. |
| **Checkout** | A host Git working tree mounted into a Sandbox read-write at the same path, with its `.git` mounted read-only on top. The Agent edits files; only the Developer commits. |
| **VM** | The virtual machine inside a Sandbox that runs Podman, and through it Kind and image builds. Its traffic leaves through the OpenShell sandbox, so the Sandbox policy applies to it. |
| **Sandbox image** | The container image a Sandbox runs: a Base image with the Sandbox layer on top. zep-dev builds it, and its tag is derived from both, so a change to either gives a new Sandbox image. |
| **Base image** | The Developer's container image, with their tools and Agents, such as dev-env's. A Sandbox image is built on it. |
| **Sandbox layer** | What zep-dev adds to a Base image so the VM can run and the Sandbox stays isolated. Its layout is a contract this context relies on. |
| **Sandbox policy** | The OpenShell policy zep-dev applies to every Sandbox when it is created. |
| **Grant file** | A real, read-only credential, rotated by hand, kept under `~/agent-grants/` and copied to the same path under the Sandbox's HOME, because clients in the VM cannot use an OpenShell provider's placeholder. Examples: GHCR `.config/containers/auth.json`, Nexus `.m2/settings.xml`. |
| **Preflight** | Every check made before a Sandbox, its VM or its files change. |
| **Creation plan** | The result of Preflight: the Sandbox spec, resolved Checkouts, Sandbox image, OpenShell providers, and the GitHub token when the GitHub OpenShell provider is missing. Creation only consumes it. |

## OpenShell terms

These come from OpenShell. Do not rename them.

| Term | Meaning in OpenShell |
| --- | --- |
| **OpenShell sandbox** | The isolated container OpenShell runs. A Sandbox is built on exactly one, with the same name. |
| **OpenShell gateway** | Holds OpenShell provider credentials, OpenShell policies and OpenShell sandbox records. Runs in dev-env. |
| **OpenShell supervisor** | The process in each OpenShell sandbox that allows or denies every outbound connection by hostname. |
| **OpenShell provider** | A credential kept by the OpenShell gateway. The OpenShell sandbox sees a placeholder, which is replaced on allowed connections. |
| **OpenShell policy**, with its **filesystem section** and **network section** | What an OpenShell sandbox may read, write and reach. The filesystem section is fixed at creation; the network section reloads. |
| **OpenShell provider profile** | The type of an OpenShell provider: its credential and the rules for the hosts it may be used with. zep-dev supplies the GitHub one, which allows reads only, named by a hash of its content. OpenShell provider profiles and OpenShell providers named `zep-dev-…` belong to zep-dev. |
| **OpenShell driver config** | Settings passed to OpenShell's Podman driver, such as mounts and CDI devices. |

## Other external terms

These come from outside this repository. Do not rename them.

| Term | Origin |
| --- | --- |
| **podman machine**, **gvproxy**, **virtiofsd**, **QEMU** | Podman and virtualisation vocabulary. |
| **CDI**, **Landlock**, **KVM**, **seccomp** | Container and kernel vocabulary. |
| **Kind** | Tool vocabulary. The VM runs Kind clusters; this context does not manage them. |
| **dev-env** | The Developer's development container. |
| **harness** | The launcher that runs an Agent through the LiteLLM gateway's OpenShell provider. |
| **GHCR**, **Nexus** | The registries the Grant files authenticate to. |
| **Environment**, **Template** | Terms of the [Development Environments bounded context](../development_environments/language.md). This context never creates or reads one; Agents create Environments inside a Sandbox with zep-dev, unchanged. |
