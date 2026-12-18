# Hermes Config Manager

Hermes Config Manager gives you a local browser interface for setting up Hermes Agent, its Docker sandbox and a Linux workspace. It also helps configure a default gateway and the Windows-to-WSL connection for Hermes Desktop.

This is a development build of foundation v7. The available workflows are listed below. The full installation and live acceptance suite is pending.

## Contents

- [Before you start](#before-you-start)
- [Launch the app](#launch-the-app)
- [Use the app](#use-the-app)
- [Windows 11 and WSL2](#windows-11-and-wsl2)
- [Troubleshooting](#troubleshooting)
- [Development](#development)

## Before you start

| Requirement | Details |
| --- | --- |
| Linux | Ubuntu 24.04 or later |
| Windows | Windows 11 22H2 or later with Ubuntu 24.04 or later in WSL2 and WSLg |
| Python | Python 3.12 or later |
| Browser | A browser on the same machine |
| Privileged changes | An xterm popup and a supported, password-required sudo policy |

Run the app as your regular Linux user. For terminal authentication and reading YAML profiles, install the Ubuntu packages with `sudo apt-get install xterm python3-yaml`.

## Launch the app

Extract the candidate ZIP into `~/.local/share/hermes-config-manager/` in your Ubuntu home. From that directory or a development checkout, run:

```sh
./hermes-config-manager
```

The app prints a loopback URL and opens your browser where available. On Windows, open the printed URL in your Windows browser. Keep the launching terminal open during the session and keep the URL private because it contains the session token. For a fresh URL, restart the app.

## Use the app

HCM scans on launch. Use **Rescan** after changing software outside HCM. Select an item to see its evidence, then open **Manage** for additional actions. Review the exact target and commands before confirming. Enter your Linux password only in the separate terminal. The browser tab keeps the session token in session storage so you can reload the page.

| Tab | What you can do |
| --- | --- |
| **Components** | Inspect and maintain **Hermes**, **LM Studio & llmster**, and **Docker & sandbox**. Select a part to see its status, paths and actions. **Support** includes prerequisites, agent tooling, linger, legacy services and WSL setup. |
| **Agents** | Configure the workspace, add or manage profiles, assign folders and review Kanban dispatch and privacy. |
| **Inference** | Select a model source, configure context and GPU use, test generation and update the default profile. |
| **Checks** | Inspect host and agent confinement, review unfinished operations, restore a Hermes recovery copy, retire selected backups and download a sanitized activity report. |

### Installation evidence and maintenance

**Not detected** means the supported locations had no matching files. **Unknown** means the available evidence was inconclusive. The shared `lms` command alone cannot verify llmster. Windows paths require a recent status update from the bundled helper for the current distro. Detection does not grant HCM permission to modify an unrecognized installation.

Actions marked **Guided steps** open instructions for software managed outside HCM. Examples include the LM Studio AppImage, removing a vendor runtime and removing a Docker image tag. Keep your model files. HCM can remove its own model service definitions separately. The Ubuntu refresh actions use the current package lists and refuse transactions involving other packages.

A recognized owner-installed Hermes checkout can be moved to private recovery storage and replaced in the standard layout. Stop gateways and close Hermes before changing installed code. The installer verifies the script digest first. Run `hermes doctor` for details if the installation reports findings.

Hermes Agent supplies the core runtime. For optional messaging, enable **Components → Support → User linger**, then use **Components → Hermes → Gateway** to set up the default unit and start it. HCM verifies its listeners before enabling startup. For the graphical interface, choose **Desktop** on native Ubuntu or **Windows Desktop** on WSL2.

For agent isolation, install the in-distro engine under **Components → Docker & sandbox**, then review **Docker group**. Membership grants root-equivalent access. Sign out and back in before running **Verify & pull image**. Disable Docker Desktop integration for this distro before switching to the Linux engine.

### Profiles and models

Choose **Agents → Workspace** to prepare `~/hermes-work`. All profiles, including `default`, use a writable directory named after the agent. The input and output directories live inside that directory. Docker provides the following access to the workspace.

| Inference | Writable directory | Read-only groups |
| --- | --- | --- |
| Cloud | `~/hermes-work/cloud-agents/<name>/` | `cloud-agents` |
| Local | `~/hermes-work/local-agents/<name>/` | `local-agents` and `cloud-agents` |

Inside the sandbox, the agent writes in `/workspace/work` and reads shared groups under `/workspace/shared/`. Other files at the root of `~/hermes-work` stay outside the sandbox. Anything placed under `cloud-agents` is visible to every cloud and local agent. Keep secrets outside the shared trees.

**New profiles** use Docker. Install the sandbox image first, then create an agent in **Agents → Add agent**. Local creation uses the default loopback LM Studio template. Cloud creation uses the `openai-codex` template in the `cloud` profile and requires separate sign-in. Install the setup tool and default-only skill under **Components → Support**. Run host setup from HCM if the sandbox cannot reach the tool.

**Existing profiles** retain their settings until you review them. Choose **Edit folders** to create the new directories, then **Review Docker access** to replace the terminal settings. Close Hermes and stop its services before applying. HCM backs up the profile and verifies the Docker mounts in a temporary container. No files are moved from older workspaces. Host execution shares the Linux account’s access and cannot enforce the rules. A configured policy describes the saved settings. Use **Checks → Agent confinement** to verify a running container. Review the policy again after changing providers outside HCM. Unknown providers are left unassigned.

The Local or Cloud badge is inferred from the model provider and endpoint. It is separate from the execution backend. Check unknown providers before giving them work. **Kanban** distinguishes unrestricted dispatch from an explicit list. **Privacy** displays key names and supports selective removal of copied credentials.

For managed Linux inference, install llmster under **Components → LM Studio & llmster**. On native Ubuntu, use the separate LM Studio app to tune models loaded in that app. **Rescan** refreshes installed paths and versions, observed desktop and llmster processes, and the separate system and HCM user service/watchdog states. Process observations do not verify endpoint readiness.

On native Ubuntu, **Check for updates** compares LM Studio, llmster or Hermes Agent with the official stable release. Rescan stays offline and clears the result. Linux Desktop and Gateway show the Hermes Agent source result, not a claim that their built or running code is current. For a verified Hermes launcher and source installation, **Upgrade Hermes Agent** runs `hermes update` in a supported terminal after confirmation. It respects the configured channel; the displayed stable release is for comparison only. A confirmed LM Studio upgrade verifies the publisher's checksum and adds a new AppImage without replacing or launching an existing copy. Owner-controlled `~/Applications` directories writable by a verified private user group are supported without changing permissions. Once LM Studio is stopped, eligible copies can be moved to Trash individually. Managed llmster upgrades pause and restore HCM's services and protect the prior runtime and CLI against installer or version-validation failure. Automatic runtime cleanup and downgrade are not supported. Independently managed installations use the vendor instructions instead.

Docker Engine reports whether its local server API meets HCM's API 1.44 baseline and whether the connection is available. HCM does not check or offer Docker Engine upgrades. Sandbox image refresh is separate from the Engine.

In **Inference → Configure** on native Ubuntu, select an available model from the verified local llmster server or enter the key manually. **Refresh models** repeats detection without starting the server or loading a model. Compare model limits, loaded settings and saved values before reviewing. GPU KV-cache placement does not indicate how many model layers run on the GPU. Unknown values are not measurements of zero. If detection is unavailable, use the exact key from `lms ls`.

The **Context length** slider and exact token field use the model's reported maximum, capped at 262,144 tokens by HCM. If the server is unavailable, the form shows that the model maximum is unknown and uses the HCM cap. Context size is not a memory estimate. HCM remembers settings independently for each native llmster model. Context, GPU offload and optional parallel predictions take effect on the next managed load. Flash attention and KV-cache placement are reported when known and are not overridden by HCM.

On compatible Hermes versions, HCM also offers **Temperature**, **Top P**, **Top K**, **Repeat penalty** and **Seed**. For temperature, **Use default** sends no HCM override, while **Custom** accepts 0 to 1. Blank advanced fields send no override. To activate or clear overrides, save the model settings, select **Apply to default agent**, review the route change, and restart the default Hermes session. Overrides use an HCM-named local provider at the same loopback endpoint rather than the built-in LM Studio route. Other profiles and clients are not configured by this action. **Reset overrides** changes only the current draft until you review and save it. Applying the profile also removes any former HCM output cap from its named local provider without changing independently configured limits.

Starting the service and applying settings to the default profile are separate actions. **Model services** still offers removal of the managed user unit files. Windows commands run in PowerShell using the helper. Generation checks send a fixed prompt to the endpoint or through the default Hermes agent.

## Windows 11 and WSL2

Run the Linux app inside the Ubuntu distro you want to manage. The Windows helper previews and applies mirrored networking and registers startup for that distro. From Windows PowerShell in the checkout or extracted candidate, replace `Ubuntu` with the exact distro name shown by `wsl --list --quiet`.

```powershell
.\hermes-config-manager-windows.ps1 -Setup -Distro Ubuntu -WhatIf
.\hermes-config-manager-windows.ps1 -Setup -Distro Ubuntu
```

Review the WSL hardening preview in the app before applying it. Once your work in all WSL distros is saved, run `wsl --shutdown` from Windows and reopen the target distro. That command stops all running WSL distros.

For native Windows Hermes Desktop, **Components → Support → Desktop connection** previews the same-machine, key-only SSH service. Paste the Windows public key in **Components → Support → Desktop keys**. Use the host, port and Linux username shown in the browser. If port 2222 is occupied, select another free port in the SSH preview. Cloud administration and remote access are outside this build.

## Troubleshooting

| What you see | What to check |
| --- | --- |
| Request refused | Open the full URL printed by the current terminal, including the session token. |
| Terminal popup unavailable | Check that xterm is installed and starts in your graphical session. For WSL2, check WSLg. |
| Sudo policy refused | The development build supports the qualified Ubuntu classic sudo and sudo-rs password-required policies. It refuses passwordless or unverified policies. |
| Docker group inactive | Sign out and in again, then retry the engine check. |
| Hermes installer digest changed | The current installer needs qualification before the app can execute it. |

Use **Checks → Activity → Download report** to export operation status without command arguments or configuration contents. From the installation directory, `./hermes-config-manager --report` writes the same report under `report/`.

## Development

See [DEVEL.md](DEVEL.md) for local offline tests, CI qualification and the candidate ZIP.
