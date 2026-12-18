# Hermes Config Manager

Hermes Config Manager provides a local browser interface for preparing protected Cloud and Local Hermes environments and managing their files.

This development build prepares the protected runtime resources and the owner File Browser. Starting a managed agent requires qualified model and client connections. The [qualification matrix](docs/owner-validation.md#isolated-cloud-and-local-hermes-v3) describes the automated checks and remaining platform limits.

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
| **Components** | Inspect and maintain **Hermes**, **LM Studio & llmster**, and **Docker & sandbox**. Select a part to see its status, paths and actions. **Support** includes prerequisites, linger, legacy services and WSL setup. |
| **Agents** | Review protected setup and inspect the Cloud and Local environments. Create and initialise profiles in Hermes. |
| **Inference** | Configure and test supported local model services. The managed default agent requires a verified model route. |
| **Checks** | Inspect host and runtime evidence, review unfinished operations, recover backups and download a sanitized activity report. |
| **File Browser** | Browse, preview Markdown, upload and download in the Cloud Library and Local Safe. |

### Installation evidence and maintenance

**Not detected** means the supported locations had no matching files. **Unknown** means the available evidence was inconclusive. The shared `lms` command alone cannot verify llmster. Windows paths require a recent status update from the bundled helper for the current distro. Detection does not grant HCM permission to modify an unrecognized installation.

Actions marked **Guided steps** open instructions for software managed outside HCM. Examples include the LM Studio AppImage, removing a vendor runtime and removing a Docker image tag. Keep your model files. HCM can remove its own model service definitions separately. The Ubuntu refresh actions use the current package lists and refuse transactions involving other packages.

Under **Agents**, review **Protected setup**. Setup reserves Docker control for the system service, prepares the two containers and keeps existing host installations and their data in place. The Linux login must lack effective Docker access. If an existing supplemental grant is removed after review, sign out of the affected sessions before setup is retried.

### Files and models

Under **Agents**, review the environment before changing a Kanban dispatch list or removing saved keys. An empty list disables dispatch. Remove a named profile from dispatch first, then confirm deletion by typing its name. Shared files remain in place. The default profile cannot be deleted.

**Back up both environments** pauses file access and copying. The system stores private copies of both homes, all three stores and the installed configuration under `/var/lib/hermes-config-manager/backups`. The protected service also makes this backup before applying profile or dispatch changes. Routine agent writes have no automatic version history. If an integrity check fails, leave the affected work stopped and preserve the private backups and incident record. Review potentially exposed credentials. Recovery staging verifies all stores before creating any replacements. A compatible service update restores the previous package if the new identity check fails. Restoring active data and reactivating agents remain unavailable in this development build.

Cloud Hermes can use the Cloud Library. Local Hermes uses the read-only independent copy and can write to the Local Safe. The background copier handles ordinary files even when HCM is closed. The File Browser shows the original Cloud Library and the Local Safe separately. Downloads inherit the destination's permissions.

Profiles in one runtime share its files and credentials. Treat Cloud publications as untrusted reference material. Owner credentials, administrator privileges and direct Windows control of WSL are outside the ordinary access boundary.

For managed Linux inference, install llmster under **Components → LM Studio & llmster**. On native Ubuntu, use the separate LM Studio app to tune models loaded in that app. **Rescan** refreshes installed paths and versions, observed desktop and llmster processes, and the separate system and HCM user service/watchdog states. Process observations do not verify endpoint readiness.

On native Ubuntu, **Check for updates** compares installed vendor releases with the official stable release. A confirmed LM Studio upgrade verifies the publisher's checksum and adds a new AppImage. Managed llmster upgrades preserve the prior runtime and restore its service state when possible.

In **Inference → Configure** on native Ubuntu, select an available model from the verified local llmster server or enter the key manually. **Refresh models** repeats detection without starting the server or loading a model. Compare model limits, loaded settings and saved values before reviewing. GPU KV-cache placement does not indicate how many model layers run on the GPU. Unknown values are not measurements of zero. If detection is unavailable, use the exact key from `lms ls`.

The **Context length** slider and exact token field use the model's reported maximum, capped at 262,144 tokens by HCM. If the server is unavailable, the form shows that the model maximum is unknown and uses the HCM cap. Context size is not a memory estimate. HCM remembers settings independently for each native llmster model. Context, GPU offload and optional parallel predictions take effect on the next managed load. Flash attention and KV-cache placement are reported when known and are not overridden by HCM.

The advanced inference fields save per-model tuning values for a managed route. Review protected setup in Agents for current execution evidence. An endpoint generation check uses a fixed prompt.

## Windows 11 and WSL2

Run the Linux app inside the Ubuntu distro you want to manage. The Windows helper previews and applies mirrored networking and registers startup for that distro. From Windows PowerShell in the checkout or extracted candidate, replace `Ubuntu` with the exact distro name shown by `wsl --list --quiet`.

```powershell
.\hermes-config-manager-windows.ps1 -Setup -Distro Ubuntu -WhatIf
.\hermes-config-manager-windows.ps1 -Setup -Distro Ubuntu
```

Review the WSL hardening preview in the app before applying it. Once your work in all WSL distros is saved, run `wsl --shutdown` from Windows and reopen the target distro. That command stops all running WSL distros.

Windows Desktop requires a verified connection to the selected contained runtime. Check its status in Agents before use.

## Troubleshooting

| What you see | What to check |
| --- | --- |
| Request refused | Open the full URL printed by the current terminal, including the session token. |
| Terminal popup unavailable | Check that xterm is installed and starts in your graphical session. For WSL2, check WSLg. |
| Sudo policy refused | The development build supports the qualified Ubuntu classic sudo and sudo-rs password-required policies. It refuses passwordless or unverified policies. |
| Docker access blocks setup | Review active Docker rights. After a confirmed membership change, sign out of affected sessions and rescan. |
| Protected file service unavailable | Review the setup result in Agents and check the installed system service. |

Use **Checks → Activity → Download report** to export operation status without command arguments or configuration contents. From the installation directory, `./hermes-config-manager --report` writes the same report under `report/`.

## Development

See [DEVEL.md](DEVEL.md) for local offline tests, CI qualification and the candidate ZIP.
