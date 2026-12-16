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

Run the app as your regular Linux user. To enable the popup on Ubuntu, install xterm from your Linux terminal with `sudo apt-get install xterm`.

## Launch the app

Extract the candidate ZIP into `~/.local/share/hermes-config-manager/` in your Ubuntu home. From that directory or a development checkout, run:

```sh
./hermes-config-manager
```

The app prints a loopback URL and opens your browser where available. On Windows, open the printed URL in your Windows browser. Keep the launching terminal open during the session and keep the URL private because it contains the session token. For a fresh URL, restart the app.

## Use the app

1. Select **Inspect components** to see what the app detects and where evidence is missing.
2. Choose a workspace under your Linux home. Select **Preview changes** and review the paths and permission changes.
3. Preview the Hermes or Docker operation you want. Confirm the displayed plan when you are ready.
4. If a terminal opens, enter your Linux password directly into sudo. Review the result in the browser.

Installing the Docker package and joining the Docker group are separate actions. Docker group membership grants root-equivalent access. After adding it, sign out and back in before running the engine and sandbox check.

The Hermes installer verifies the vendor script's digest first. If Hermes Doctor reports findings after install, the page shows the count. Run `hermes doctor` in your terminal for the details.

To set up the gateway, enable linger with the terminal prompt, then preview and install the user gateway. Preview **Start the installed Hermes user gateway** separately. The app checks its listeners before enabling the service for future sessions.

Under **Agents**, install the default agent tooling after you have created a workspace. Choose local Docker, local host or ChatGPT in Docker when previewing a new profile. Local profiles need a working loopback model configured in Hermes. Cloud profiles use an `openai-codex` model template from the `cloud` profile and leave sign-in to you.

Use **Check confinement** to compare a managed profile's configuration and running container with its recorded policy. Use **Kanban** to review which profiles can receive tasks. **Privacy** shows credential key names and lets you preview removal of copied keys from a cloud profile.

Under **Model source**, select cloud only or a local source. Enter the model key reported by `lms ls`, choose the context length, and preview the settings. For Ubuntu and WSL2, select the local llmster source and preview the official installation before configuring a model. The update preview runs the same installer after pausing the managed service and watchdog, then restores their prior running state. For Windows llmster, the installation preview provides a PowerShell command that runs the official installer from Windows. The Linux and Windows actions use the current vendor downloads. Download the helper in the app or use the copy in the candidate ZIP. The generation checks send a fixed prompt to the model endpoint or through the default Hermes agent and report the loaded context when available. Use the vendor’s `hermes model` command to choose a model directly in Hermes.

Under **Maintenance and backups**, preview Hermes and sandbox image updates, repair the default tooling, or select private backups to remove. To repair the recorded Docker mounts for an existing confined profile, use **Agents → Modify or delete a named profile**. Select **Detect installed assets** before replacing or removing an existing component. The preview shows which assets the app can safely identify. A recognized owner-installed Hermes checkout can be moved to private recovery storage and replaced in the standard layout. Preview system gateway removal by service name. To replace Docker Desktop integration with the in-distro engine, turn off integration for this distro in Docker Desktop first, then rerun discovery. The in-distro engine uses a separate data directory.

## Windows 11 and WSL2

Run the Linux app inside the Ubuntu distro you want to manage. The Windows helper previews and applies mirrored networking and registers startup for that distro. From Windows PowerShell in the checkout or extracted candidate, replace `Ubuntu` with the exact distro name shown by `wsl --list --quiet`.

```powershell
.\hermes-config-manager-windows.ps1 -Setup -Distro Ubuntu -WhatIf
.\hermes-config-manager-windows.ps1 -Setup -Distro Ubuntu
```

Review the WSL hardening preview in the app before applying it. Once your work in all WSL distros is saved, run `wsl --shutdown` from Windows and reopen the target distro. That command stops all running WSL distros.

For native Windows Hermes Desktop, the **Windows Desktop connection** section previews the same-machine, key-only SSH service and accepts the Windows public key. Use the host, port and Linux username shown in the browser. If port 2222 is occupied, select another free port in the SSH preview. Cloud administration and remote access are outside this build.

## Troubleshooting

| What you see | What to check |
| --- | --- |
| Request refused | Open the full URL printed by the current terminal, including the session token. |
| Terminal popup unavailable | Check that xterm is installed and starts in your graphical session. For WSL2, check WSLg. |
| Sudo policy refused | The development build supports the qualified Ubuntu classic sudo and sudo-rs password-required policies. It refuses passwordless or unverified policies. |
| Docker group inactive | Sign out and in again, then retry the engine check. |
| Hermes installer digest changed | The current installer needs qualification before the app can execute it. |

Use **Download diagnostic report** to export operation status without command arguments or configuration contents. From the installation directory, `./hermes-config-manager --report` writes the same report under `report/`.

## Development

See [DEVEL.md](DEVEL.md) for local offline tests, CI qualification and the candidate ZIP.
