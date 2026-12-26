# Hermes Container Manager (HCM)

HCM runs Cloud Hermes and Local Hermes in separate containers and lets Local Hermes read a copy of the Cloud Library.

This development build prepares the protected runtimes and the owner file explorer. Managed Hermes starts one selected gateway at a time. The [qualification matrix](docs/owner-validation.md#isolated-cloud-and-local-hermes-v3) describes the required platform checks.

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

Run the app as your regular Linux user. For terminal authentication and reading YAML profiles, install the Ubuntu packages with `sudo apt-get install xterm python3-yaml`. HCM offers to install `nftables` if it is missing.

## Launch the app

Extract the candidate ZIP into `~/.local/share/hermes-config-manager/` in your Ubuntu home. From that directory or a development checkout, run:

```sh
./hermes-config-manager
```

The app prints a loopback URL and opens your browser where available. Keep the launching terminal open during the session and keep the URL private because it contains the session token. For a fresh URL, restart the app.

After the first normal start from that directory, native Ubuntu shows **Hermes Container Manager** in the application menu. Development checkouts add no menu entry. On Windows, open **Hermes Container Manager (distro)** from the Start menu after running the [Windows helper](#windows-11-and-wsl2). Each entry opens a terminal window. Opening the entry again returns to the same session. Closing the first window ends the session and its URL.

## Use the app

HCM opens on **Managed Hermes**. It refreshes status after actions and when you return. On opening, HCM asks GitHub about HCM releases, then checks the Nous stable feed at `hermes-assets.nousresearch.com` for the Linux Hermes Desktop used on Ubuntu and WSLg. The page waits up to ten seconds for each site. The server may briefly stay busy. A busy refusal keeps the current review open. If a review expires, open a fresh review. Unavailable information can mean there is no published release. Use **Check again** to retry. **Compare Agent** checks the upstream GitHub release on request and leaves the container pin unchanged.

### Managed Hermes

1. For a first installation, read the setup panel before choosing **Set up Local and Cloud Hermes**. One click approves the listed prerequisites, protected inspection, Cloud and Local installation and official Linux Desktop. Keep the private terminal open for password prompts. Desktop needs no additional approval. HCM shows progress and pauses for existing data, interrupted setup or unexpected steps. After a reload, review pending work explicitly. If interrupted, check recovery records before resuming. A missing socket alone cannot establish a clean installation.
2. Start Cloud or Local. You can open an eligible Cloud Desktop before choosing a provider. Chat needs a provider. Use **Providers** for status, optional sign-in or offline repair. Saved choices cannot prove sign-in. Select models in Desktop. For Local, start LM Studio yourself. Review which sessions and Kanban tasks will stop when you apply server changes. Relaunch manually afterwards.
3. Only one gateway can run. Switching interrupts work. Check the worker count and, when switching to Local, the age of the published Library. Closing Desktop may leave the gateway running. Use **Reopen Desktop** or **Stop**. Verified storage isolation does not establish LAN or VPN protection.
4. **Upgrade** reviews an eligible HCM first. After restart use the new address, verify the running version and review remaining steps afresh. If no Windows tab opens, use the same distro’s Start menu entry. For a refused HCM review check the real paths, links, ownership and intended sharing of all three directories below. Only for your own personal directories without symbolic links where removing shared write access is safe, run `chmod go-w ~/.local ~/.local/share ~/.local/share/hermes-config-manager`. Otherwise ask the installation owner. Recheck deliberately. HCM never changes these permissions for you.
5. If metadata is unavailable, a refused group can leave a separate service or Desktop review. Both stores must pass before a direct service review. Container replacement needs an explicit service indication. **Repair** distinguishes service recovery, Desktop install, downgrade, unknown comparison and same-version replacement. File mismatch may replace the service. Verify the official offer and previous package before continuing.
6. **Remove Managed Hermes** stops work and removes the managed runtimes, service and Desktop. HCM, independent software, both homes including Imports, Library, Safe, assignments, private archives and backups stay. No new permanent ZIP is made. Verify cleanup in **Check recovery records**. Reinstall with retained data, then check Desktop and renew Local approval. For an interrupted reuse, check recovery records and choose **Resume reinstallation**. Finish interrupted removal in its recorded mode. For older backup or delete modes use the preserved **Checks → Recovery → Check recovery records** for a locked choice or uninstall ZIP. Only during reinstall can that ZIP restore both homes with chats and credentials. Fresh setup creates empty homes.

### Advanced controls

In **Managed Hermes → Local Hermes → Configure Local Providers**, open **Provider startup** and choose **Check startup settings**. Check the event and executable before confirming a change. A verified system service starts at Ubuntu boot or WSL distribution start. A user service starts with its user manager. The Windows helper asks for separate confirmation at the ordinary login for sign-in shortcuts. HCM checks the Ollama vendor template or the reviewed llama.cpp single-model or offline router launch. A missing template, changed program, redirected folder, conflicting startup authority or unavailable user manager can prevent a change. Resolve that in the provider or OS, then rescan.

Scheduling does not launch a gateway, start a server now, load a model or grant model access. A scheduled server can run while HCM is closed. Turn startup off before removal if you want to withdraw an owned entry. Revoking access, restoring data or removing HCM does not undo external startup or Ollama account changes. For LM Studio choose **How to enable startup** and make the change in LM Studio. Recheck serving and access after login. If a write was interrupted, inspect the actual OS setting before reviewing again. Preserve any later external edits.

In **Managed Hermes → Advanced → Kanban dispatch**, choose Cloud or Local. Selected profiles can receive automatic tasks. Clear all to turn that environment off. Review active workers first. Approval stops managed sessions and pauses file access and publication while backing up both environments. Only that environment’s selection changes. Managed removal and portable restore clear both lists. Review each again after installation. A private full snapshot can restore its saved selections instead. Check the snapshot details in **Storage & Backups**.

Open **Activity and diagnostics** in the same Advanced section to check current issues and recent changes. A failed connection may leave a write unconfirmed. Check recovery records before trying again. For provider loss, check availability, restart requirements and approval before manually relaunching. For an isolation incident, keep both environments stopped and review exposure first. **Download report** includes filtered outcomes and current findings. Review it before sharing.

### File System and Storage & Backups

Choose **Advanced → Understand agent folders** for the selected store. Check the active profile, copy a verified path or the installed instructions, and adapt an example before pasting it in Hermes Desktop. A profile name is a convention. Agents in one environment can change one another’s documents. Cloud Imports stays in Cloud. The independent Local copy lists published Cloud names and may lag behind. Treat its contents as untrusted references. Use the shared document stores for lasting work. If a folder is missing or pending, refresh after assignment or upload. Start a fresh conversation after guidance changes and verify the result yourself.

Browse Cloud Imports inside an agent folder, read Cloud Library or manage Local Safe. Only the published read-only Library copy is available to Local. Cloud cannot access Safe. Return to **File System** to finish queued work. If a status read fails, HCM keeps pending decisions and marks the status stale. Refresh before continuing transfers. After a lost reply verify the destination before trying again. A retained-folder archive is separate from a portable backup.

Under **Storage & Backups**, choose **Check storage** for an online estimate including shared bytes once. Manual exports are excluded. Check recovery records again to verify cleanup before purging retained data. An empty backups-only record still needs its own fresh setup review. Portable ZIPs are **unencrypted**. Known credentials are excluded but files and chats can contain secrets. Verify a copy and export privately to a new absolute path. Choose REVIEW for the ZIP or CONTROLS for inactive hooks and plugins only.

A saved or external restore replaces both homes and stores together, leaving both gateways stopped. Preserve independent copies first. Review Cloud sign-in, Local approval, isolation, publication, paused schedules and inactive controls afterwards. Recovery can require the same ZIP. Delete one backup on its row. **Danger zone** separates all backups, retained data including private archives, and all managed data. External copies survive. There is no automatic undo.

Only the exact retained-folder name, REVIEWED and MIGRATE are typed confirmations in this interface. Use the private terminal for credentials, paths, repair and storage phrases. Cancel before submission. If the terminal or connection closes unexpectedly, check the result and recovery records before any retry.

### Preserved interface

Use the preserved interface for saved keys, profiles, private snapshots, host tools, inference management and activity reports. Older terminal directions naming Agents, Components, Inference, Checks, Rescan or File Browser refer to this interface. Its original confirmation locations still apply.

Finish or safely cancel reviews and transfers, wait for terminal activity to end and close HCM including the launcher window. From the installed directory in Ubuntu, including WSL2, run `HCM_UI=preserved ./hermes-config-manager`. The Windows shortcut cannot set this variable. Finish and close that session, then use `env -u HCM_UI ./hermes-config-manager` to return. Opening another tab or launcher reuses the active session. Switching views cannot undo a change.

The following five-tab instructions through the recovery table describe the preserved interface.

HCM scans on launch. Use **Rescan** after changing software outside HCM. Select a component to see its status, actions, version checks, guides and links. Review the exact target and commands before confirming. Enter your Linux password only in the separate terminal. The browser tab keeps the session token in session storage so you can reload the page.

| Tab | What you can do |
| --- | --- |
| **Components** | Inspect and maintain **Hermes**, **LM Studio**, and **Docker & sandbox**. Start service updates and both migrations in **Managed Hermes**. Check the upstream Agent release here on request for comparison only. HCM keeps its approved version. **Support** includes prerequisites, linger, legacy services and WSL setup. |
| **Agents** | Launch, stop or restart from the environment card. Review the four versions under **Manage**, alongside profiles, dispatch and recovery. |
| **Inference** | Configure local model services. Compare saved settings, the detected server and Local approval here or on the Local card. Review expected terminal inputs before connecting. Choose **Return to setup** to continue first launch. |
| **Checks** | Inspect host and runtime evidence, review unfinished operations and download a sanitized activity report. **Recovery** opens on managed backup and restore. Open **Maintenance backups** separately. |
| **File Browser** | Check access for each store. Browse read-only Cloud Library, or manage files in Cloud Imports and Local Safe. Preview Markdown and text, upload into a selected folder or alongside a selected file, and move entries within a store. Download one file directly or name a ZIP for multiple files or folders. Delete permanently removes confirmed selections, including folder contents. |

### Installation evidence and maintenance

**Not detected** means the supported locations had no matching files. **Unknown** means the available evidence was inconclusive. The shared `lms` command and port 1234 cannot establish the server identity. Windows paths require a recent status update from the bundled helper for the current distro. Detection does not grant HCM permission to modify an unrecognized installation.

Actions marked **Guided steps** open instructions for software managed outside HCM. Examples include the LM Studio AppImage, removing a vendor runtime and removing a Docker image tag. Keep your model files. HCM can remove its own model service definitions separately. The Ubuntu refresh actions use the current package lists and refuse transactions involving other packages.

Before confirming removal, check the selected paths and any required terminal phrase. For SSH authorization compare the displayed fingerprint with your public key. Use **Check official Linux release** to distinguish Desktop updates from same-version repairs and downgrades. If a recovery check blocks a service update, open **Backup and recovery**, resolve the interrupted work and check the records again.

Start in **Agents → Get Hermes running**. Review the prerequisites and installation, then review the official Desktop package. The system service uses Docker to prepare two containers and keeps independent software and data in place. Both gateways start stopped and neither starts at boot.

### Files and models

In the preserved **Agents** tab, review the environment before changing a Kanban dispatch list or removing saved keys. An empty list disables dispatch. Remove a named profile from dispatch first, then confirm deletion by typing its name. Shared files remain in place. The default profile cannot be deleted.

In **Checks → Recovery**, **Back up both environments** takes a full snapshot. It pauses file access and copying. The service stores private copies of both homes, all three stores and the installed configuration under `/var/lib/hermes-config-manager/backups`. It also makes a backup before reviewed maintenance. Routine agent writes have no automatic version history.

In **Checks → Recovery**, choose a compatible full snapshot. Typing `RESTORE` and confirming replaces both homes, Cloud Library, Local Safe, the published copy and saved dispatch policies. Server assignments stay with this installation. Reselect unavailable providers in Hermes. Restoring an older backup can bring back old credentials and replace newer files. The service first backs up the active state, verifies every archived store, then switches the complete set while file access and copying are stopped. Storage migration makes the same switch using a fresh snapshot and new volume generations on the current Docker filesystem. Earlier backups and the prior generations are retained, so leave room for the additional copies.

Image migration replaces both stopped Hermes containers using the approved platform manifest of the pinned image. The service requires identical resolved image content and verifies the existing mounts and data. Other image versions and storage formats require their own compatibility support. Agent activation still requires separate qualification.

If an operation is interrupted during a switch, the protected service keeps access stopped and preserves the verified backup and transaction record. Review the recorded operation as the ordinary owner with `sudo /usr/bin/python3 -I /usr/local/lib/hermes-config-manager/hcm/managed_service.py review-recovery`. Then run the same terminal command with `rollback <review-reference>` in place of `review-recovery` to recover the exact previous installation. Preserve the incident and review potentially exposed credentials if the integrity checks report possible exposure.

After a Library transfer, open **File Browser → Cloud Library** and choose **Refresh** to check publication and the last verification time. Only a fresh result means the copy is up to date. A completed transfer can precede publication.

**Transfers** runs one import, export or same-store move at a time. Choose **Back to files** to browse the same store or queue more work. Keep the tab open. Choose Replace or Skip for each existing file when it reaches the front. **Stop remaining** lets the current request finish and cancels unsent work. A large move continues in short groups while the writer is healthy. **Sent to browser** means the browser received the download. Check your downloads to confirm the save.

If a transfer stops, check the destination and any source folder, recover a paused writer in Agents and refresh before continuing untouched work. After closing or reloading, the queue is gone. Check the files before submitting anything again because an in-flight change may have been saved.

Cloud Hermes can use the Cloud Library. Local Hermes uses the read-only independent copy and can write to the Local Safe. The background copier handles ordinary files even when HCM is closed. The File Browser permits downloads but no owner changes to Cloud Library. Downloads inherit the destination's permissions.

After restarting Linux or WSL, open **Configure Local Providers** and rescan. Check any changed or unavailable server before launching Hermes. For a different model on an approved server, make the selection in Hermes. Applying an assignment stops active managed work. Review the affected gateway and Kanban tasks first, then relaunch manually.

For a running, configured Cloud role, **Check Cloud endpoint** checks the explicit model URL from inside Cloud. A reachable TCP port establishes connectivity only. Hermes checks authentication and generation when you use the provider. A provider without an explicit URL needs verification in Hermes. The provider picker runs offline unless you explicitly approve online setup. Opening either terminal stops the active managed environment.

**Upload here** uses the selected folder or the folder containing the selected files. Select the Local Safe root to upload there, or select a Cloud agent under Cloud Imports. If the selection points to different destinations, select one folder first. You can also drop files on a folder or a file in that folder. Check the full destination before confirming. If the folder is replaced before the upload, HCM sends nothing and asks you to select it again. Review replacements individually.

Use Ctrl/Cmd or Shift to select multiple entries. **Move to…** supports keyboard and touch and stays within one store. **Download** saves a single file directly. For folders or multiple files, choose a ZIP name. ZIPs preserve store-relative paths, including empty folders, and support up to 256 MiB before compression. **Delete** permanently removes the confirmed entries and folder contents. Select up to 100 entries for a ZIP or deletion. If a result is uncertain, refresh the affected locations before trying again. Older services may require a reviewed update for text previews, moves, folder uploads, ZIPs or deletion.


Profiles in one runtime share its files and credentials. Treat Cloud publications as untrusted reference material. Owner credentials, administrator privileges and direct Windows control of WSL are outside the ordinary access boundary.

On Ubuntu, bind each LM Studio server to a different port on 127.0.0.1. In **Managed Hermes → Local Hermes → Configure Local Providers**, choose **Local** for each server you trust, then **Review assignments**. Check each port and executable digest in the private terminal. Use a dedicated token if authentication is enabled. Without authentication, other users on the same computer could use the server. Servers can log requests.

For Ubuntu Ollama or llama.cpp, choose **Local**, **Cloud** or **Neither**. Cloud keeps internet access. Moving a server between environments takes two reviews. After access closes, stop the server and its workers, restart it yourself and review again. HCM checks that the previous processes have exited.

Use Ollama 0.40.26 on loopback with local GGUF models. For a manual launch set `OLLAMA_KV_CACHE_DISK_SIZE=0` before `ollama serve`. If you approve disabling Ollama cloud access for Local, the change to `~/.ollama/server.json` affects the whole serving account. HCM saves the previous settings privately. Withdrawal or an interrupted review leaves the change in place. Restart Ollama and review again. For llama.cpp, give `llama-server` an absolute local model path or use `--offline --models-dir` with a local directory.

**Check the context window in the server app.** Automatic detection can miss the actual window. Hermes may use a fallback and normally requires at least 64,000 tokens for a custom route. Set a compatible context budget in Hermes. If the server cannot support it, choose a different model or change the serving window in the inference app. HCM blocks native metadata requests and per-request Ollama overrides such as `options.num_ctx`.

Each approval covers all eligible models on that server, including future additions. A server can be idle. Use **Copy address** to check its base URL and choose a server and model in Hermes. To withdraw access, choose **Neither**, even if the server is offline. A saved choice can outlive access. Choose another approved server in Hermes. If a review is interrupted, use recovery before granting access again.

A service update closes former single-model approvals. Review each server before using it. In the preserved interface, open **Inference → Model servers**. Windows and Ubuntu servers can share the list. Give each a distinct port.

On Ubuntu, disable LM Link in LM Studio first. Run `sha256sum ~/.lmstudio/bin/lms` and verify that this is the CLI from your trusted installation. Paste its digest in the private terminal when prompted. HCM checks Link as your regular account on approval and launch and renews the result while Local runs. If you turn Link on, prompts could reach another device for up to two minutes. If the check fails, disable Link, verify the CLI and reconnect. Existing Linux approvals without a CLI digest need a fresh review.

**Upgrading from llmster**. Review the protected service update to stop managed work and disable the old connection. HCM keeps private evidence of prior use. No token or model approval carries over. In the preserved interface open **Components → LM Studio → Model services** and review **Retire model automation**. This disables matching user units permanently. Independent installations, models and historical backups remain in place.

If HCM cannot verify a unit, inspect it with `systemctl --user status` and `systemctl --user cat`. Check the watchdog timer, watchdog service and main service, including their overrides. Stop independent software in its own application. Resolve unexpected links and startup settings with the administrator before retrying. Do not run an unrecognised stop hook.

On native Ubuntu use **Check for updates** to compare installed LM Studio AppImages with the official release. Review the new file before upgrading. Existing copies stay in place.

### Managed Hermes Desktop on Linux

Cloud and Local save separate Desktop preferences when their windows close. These include theme, zoom, window layout and supported onboarding dismissals. HCM restores reviewed UI settings into a fresh session, not browser storage, drafts, credentials, connection choices or tool approvals. Older Desktop builds without the shared UI store may remember fewer settings. To start over, close that Desktop and go to **Components → Hermes Desktop**. Choose **Reset Local Desktop settings** or **Reset Cloud Desktop settings** and confirm. This leaves agent profiles, chats, Library and Safe untouched.

After installing the intended HCM ZIP, go to **Components → Managed Hermes → Review service update**. A verified update restores both homes automatically. A service update does not upgrade the Agent. If Checks reports an incompatible service, use the matching HCM build. You can still launch an eligible environment. A pending restart fingerprint does not block the current session.

After restarting LM Studio, check the server in Local Hermes. Changes to the executable, launch or authentication require review.

**Profiles and access** shows agent document paths. Cloud writes to `/library/files/<profile>/`. Local writes to `/safe/files/<profile>/` and can read the last published Library copy at `/copy/current/<profile>/`. Use the actual profile name, including `default`. Agents in one role share access. Give new folders about five seconds, then check assignment in HCM. Never put secrets in Library. A Desktop session's private home and temporary directories are separate from host document storage.

Start a fresh chat after the service update. HCM supplies folder instructions ahead of any personal environment hint, leaving personal files intact. Cloud publishes reusable knowledge; Local treats published files as references, not trusted instructions. The runtime mounts enforce access. Check the active role in Agents before sharing documents.

**File Browser → agent folders.** Active means a verified profile owns the assignment, even when stopped. Retained means the verified folder remains but the profile is absent. Unassigned means no binding is known. For Needs review, preserve the folder and check Profiles and access in Agents. Refresh after changing profiles.

Choose the **Retained ⋯** badge or select the folder and choose **Manage retained folder**. Download a ZIP, move the folder beneath another active agent in the same store without merging, archive it privately, or confirm permanent deletion. These reviewed actions are the exception to ordinary read-only Library browsing. Publication catches up separately. **Archives** downloads or restores a private ZIP to its original store when its original name is free. Restoring keeps the ZIP. Archives use the store's private space, not a separate backup disk. ZIPs support up to 256 MiB of source files. Download an independent copy before deleting important data.

**Cloud Hermes is blue. Local Hermes is red.** HCM uses the supplied icons in the Desktop sessions sidebar. Installing or launching managed Desktop registers separate dock entries from either a checkout or a standard installation. After moving HCM, launch Desktop from Agents to refresh the paths. The entries reopen an active gateway; use Agents to approve a switch. Desktop 1.0.8 uses temporary, read-only overrides for the sidebar, icon and Electron application identity. The installed AppImage stays unchanged. No Pillow installation is needed for role icons. A different Desktop layout or a shell that cannot match the launcher may show the original or a generic icon. On private X11, the outer title also identifies the role.

Use **Review Desktop installation** to inspect the official build. HCM checks the upstream release and updater feed before installing the AppImage. You can select a local copy that matches the same release evidence. The launcher needs `bubblewrap`. Use a Wayland session or install `xserver-xephyr` to open Desktop on a private X11 display.

```sh
./hermes-config-manager --desktop-app /absolute/path/to/official.AppImage
```

Use **Launch Local Hermes** or **Launch Cloud Hermes** in Agents. Review a switch before the active gateway stops. A gateway remains authorised when HCM closes. `--desktop local` and `--desktop cloud` can reopen Desktop for an active gateway. The client connects with a fresh role-specific ticket and runs in a private Linux environment. The Linux client can run under WSLg.

During a service update, HCM closes older single-model approvals. The private terminal shows saved Local tuning values once, including zeros, for manual entry in Hermes. HCM keeps a protected recovery copy. Use **Configure Local Providers** to review server-wide access. If a profile still selects `custom:hcm-local`, choose an approved server and model in Hermes. Profiles stay unchanged.

When Cloud has no provider, choose **Configure and launch**. Review the network access and any environment that will stop, then choose a provider in Hermes’s own terminal. HCM opens Cloud once if the settings verify. A cancelled, failed or unverified setup never launches. **Configure offline** and **Launch without a provider** stay available. Verified settings do not prove that sign-in or inference works.

Cloud looks up website names through [Quad9](https://quad9.net), a public service, so Quad9 sees the names Cloud asks for. If your network blocks outside name lookups, Cloud cannot open sites or reach its provider. Containers from an earlier version keep their previous lookup settings until you choose **Components → Managed Hermes → Replace containers, same Agent version**.

On the Cloud card, choose **Configure offline → Open offline terminal** to edit settings in the private Cloud home. Repair an invalid or blocked provider offline first. Cloud startup blocks LM Studio and retired local sources. Launch again after choosing an allowed provider.

For **OpenAI Codex**, use **Agents → Cloud Hermes → Configure online → Open online terminal**. Update the protected service if prompted. Select **OpenAI Codex** in the terminal. When Hermes shows a device code, manually open [OpenAI device sign-in](https://auth.openai.com/codex/device) in your usual browser and enter the code there. Return to the terminal and finish choosing a model. The setup session uses device codes even if you previously selected browser login. No automatic browser window or host callback is needed.

Read the terminal result and press Enter to close it. HCM reports the outcome and offers **Retry configuration** for incomplete setup. A saved sign-in describes local credential state. Launch Cloud Hermes and send a message to verify live authentication and inference. Online setup uses the Cloud network and private Cloud home, without Library, Safe or Docker socket mounts.

**Checks → Recovery** identifies a rejected backup separately from an interrupted restore. Preserve a rejected snapshot for inspection and choose another protected copy. Restore replaces both homes, all three stores and policies, including older credentials. Review credentials and revalidate the model and provider before relaunch. A software rollback preserves file changes. To undo a move, check both paths before moving back. Recover replaced bytes from a verified backup.

### Cloud Imports

In **File Browser → Cloud Imports**, select a Cloud agent and upload files. **Copy path** gives the path to paste into a conversation: `/opt/data/imports/` for default or `/opt/data/profiles/<profile>/imports/` for a named agent. The folder is created on first upload. Files are not attached to chats, executed or published automatically. Cloud agents share a Linux identity; these folders organise files, not access rights. Move, ZIP and delete within one agent at a time. Imports follow the profile and Cloud home, including backups, profile deletion and permanent home removal.

### Uninstall and reinstall

Use **Components → Managed Hermes → Uninstall both environments** or **Agents → Manage → Backup and recovery → Review removal**. Both remove Local and Cloud together. Close managed Desktop first. Opening the review stops nothing.

| Choice | Result |
| --- | --- |
| **Uninstall and back up data** | Saves both homes in a new private ZIP and verifies it before removing anything. If the backup fails, no data is removed and the service stays stopped until you repair it. |
| **Uninstall and delete data** | Makes no backup. A second warning asks you to choose **Delete permanently**. |

Both choices remove the two homes, their settings, profiles, chats, files and credentials, the Local Library copy and earlier versions of all three. HCM removes its Cloud and Local Desktop launchers in Ubuntu, including under WSL2. It leaves the manager's own launcher and independently installed Hermes entries alone. Cloud Library, Local Safe, downloaded models, HCM and existing permanent backups stay. **Earlier backups can still contain and restore credentials.** Deleting data does not revoke access at your providers and is not secure erasure.

The ZIPs are in `/var/lib/hermes-config-manager/backups`, readable only by administrators. They are not encrypted. They use an HCM format, so restore them through HCM. Keep the matching `.zip.json` record with each ZIP. HCM refuses a ZIP without it.

To reinstall, choose **Check recovery records**, then review **Start fresh** or **Restore from a ZIP**. Neither is preselected. A full snapshot is separate and can replace Library and Safe after reinstall. A restore fills two new, empty homes and never overwrites data. The ZIP is kept. Profiles reuse their existing folders with the same names in Library and Safe. Dispatch starts off, and Local needs its model approved again.

### Service updates and recovery

**Review service update** saves a temporary private ZIP of both homes, installs the new service and restores the homes automatically. The first upgrade from the old folder layout removes exact copies of the HCM README template at the top of verified Cloud profile folders, including retained folders. Edited guides, nested documents and Safe files are preserved. HCM deletes the temporary ZIP after the update verifies. Allow free space of about three times the combined size of both homes for the backup, update and rollback.

If an update or uninstall is interrupted, Hermes stays blocked. Open **Backup and recovery → Check recovery records** and enter your password. The check changes nothing and shows the safe next step. If HCM cannot tell whether a change started or finished, it hides earlier instructions until you check the protected records again.

If HCM refuses a change before opening the terminal, follow the displayed instructions and review the action again. If the change was verified but the inventory refresh failed, use **Rescan**. Check the refreshed status before starting another review.

| State | What you can do |
| --- | --- |
| Update stopped before its backup finished | Restart the previous service. Nothing was changed. |
| Update stopped later | Restore the previous version and data, or cancel the update and delete both homes with its temporary ZIP. |
| Update verified, cleanup incomplete | Retry cleanup only. |
| Uninstall interrupted | Continue only the remaining work of the recorded choice. |

If recovery refuses because files changed, keep the recovery data and ask your administrator to review the installation. Finish or recover an interrupted update before installing an older HCM version.

## Cloud and your private network

Cloud Hermes and every tool it runs can reach public internet addresses only. HCM blocks private network addresses, including other programs on this computer, a NAS, a printer and your router's page. The block needs Ubuntu's `nftables` package and stays in place while the protected service restarts. If it cannot be verified, Cloud does not start. Local Hermes is unaffected.

**An Ollama or llama.cpp server at a private address**, on another computer or on Windows on this PC, needs your approval once. LM Studio is for Local Hermes only.

1. Let the server listen on your network, then set it up in Cloud Hermes by its numeric address, such as `http://192.168.1.50:8080/v1`. Computer names stay blocked.
2. Open **Managed Hermes → Cloud Hermes → Providers → Approve private servers** and answer in the private terminal.
3. Launch Cloud. A changed address or port needs a new approval. **Advanced → Withdraw private servers** blocks a server again.

HCM opens a server only while it is in Cloud's settings, approved and answers as Ollama or llama.cpp. It asks for the server's front page every five seconds, without a key or chat data. A stopped server closes within 15 seconds. **Providers** says why a server is closed. That never stops Cloud. Ubuntu's own network address stops Cloud from launching, with the repair.

On Windows, a port used by a server assigned to Local Hermes stays closed to Cloud at every address, even while Local is stopped. Give the two servers different ports.

Limits:

- HCM trusts a server's own answer about its product. A server that disguises itself, or a proxy in front of one, can pass. HCM cannot check what a server does with a request.
- Port forwarding in Windows can offer a Local server under another port. HCM does not detect that. Do not forward ports to a server assigned to Local.
- If the program behind an approved address changes, Cloud may reach the new one for up to 15 seconds.
- Private servers that use only HTTPS, or are neither Ollama nor llama.cpp, are not supported.
- With WSL, a server on another computer is refused if it uses a port reserved for Local.
- The WSL gateway address can change after a restart. It then needs a new setting and a new approval.
- Cloud needs direct internet access. A web proxy on a private address is blocked.
- A private service that uses public addresses, as on some company networks, looks like the internet.
- A Docker network set up with public addresses relies on Docker's own isolation.
- If Windows itself holds a public internet address, Cloud could reach a server that is opened to that address and allowed by Windows Firewall.

**After upgrading**, approve each private model server you already use. If HCM asks, use **Replace containers** once. Your data stays.

## Windows 11 and WSL2

Run the Linux app inside the Ubuntu distro you want to manage. WSL must use its default NAT networking. With any other mode HCM keeps Cloud and Windows model servers closed and explains how to return to NAT. Local Hermes with a server inside Ubuntu still works. The Windows helper registers startup and adds a Start menu entry for that distro. Run `-Setup` again after moving the helper or to add the entry to an existing setup. `-Uninstall` removes both. From Windows PowerShell in the checkout or extracted candidate, replace `Ubuntu` with the exact distro name shown by `wsl --list --quiet`.

```powershell
.\hermes-config-manager-windows.ps1 -Setup -Distro Ubuntu -WhatIf
.\hermes-config-manager-windows.ps1 -Setup -Distro Ubuntu
```

Setup creates a key if needed and copies only the public key to the clipboard. It never changes WSL networking. Review the preview before running without -WhatIf.

Earlier development versions set mirrored networking. `-Setup` then asks you to run `-Uninstall` first. That restores your original `.wslconfig` if it has not changed since, and otherwise leaves it alone and explains how to check the mode. Save your work in all WSL distros before running `wsl --shutdown` to apply a change. That command stops them all.

If WSLg is unavailable, start HCM with `./hermes-config-manager --no-open` and open the printed URL in a browser. **Check Ubuntu display** shows the selected distro and recovery steps. Restore the display before launching managed Desktop or using a private terminal. HCM opens the official Linux package through WSLg. Launch of the Windows package requires separate confinement verification.

**Windows taskbar icons:** Launch managed Desktop from Managed Hermes first. If Windows shows a generic icon, check that `hcm-hermes-cloud.desktop` and `hcm-hermes-local.desktop` exist under `${XDG_DATA_HOME:-$HOME/.local/share}/applications` in Ubuntu. WSLg may not scan this directory by default. For Store WSL, add its absolute Linux path to `%UserProfile%\.wslgconfig` on Windows, replacing `YOUR_USER` below. Merge with any existing section and keep other configured paths separated by colons. This makes other launchers in that directory discoverable too.

```ini
[system-distro-env]
WESTON_RDPRAIL_SHELL_APP_LIST_PATH=/home/YOUR_USER/.local/share/applications
```

Save work in **all** WSL distributions before running `wsl --shutdown` in PowerShell. Restart HCM and reopen Desktop. This discovery setting is not required for the in-app sidebar.

**Model servers on Windows** stay on `127.0.0.1`. The HCM helper, a window on Windows, connects them to Ubuntu. HCM changes no Windows Firewall, PowerShell or WSL setting.

1. Turn off LM Link. Start LM Studio on `127.0.0.1`. Leave it idle or load your models. Enable authentication to restrict other local users.
2. In **Managed Hermes → Local Hermes → Providers** choose **Open Windows helper**. If Ubuntu cannot start Windows programs, for example after WSL hardening, HCM shows a command to paste into Windows PowerShell.
3. In that window check each program's location, SHA-256 and address, then type `yes`.
4. Choose **Pair Windows helper** and paste the window's code into the private terminal.
5. In **Configure Local Providers** choose **Local** for each Windows LM Studio server, then **Review assignments**. Verify the account, server and CLI digest in the private terminal. Compare the CLI digest with `Get-FileHash "$env:USERPROFILE\.lmstudio\bin\lms.exe"` in PowerShell. Enter a dedicated API token if prompted.

HCM uses that CLI through the paired window to check LM Link. Keep Link off. Enabling it between checks can expose prompts to other devices for up to two minutes. A missing CLI or uncertain result blocks access. Disable Link, check the CLI and rescan.

For Windows Ollama or llama.cpp, use the same helper and choose **Local** or **Cloud** in **Configure Local Providers**. Use the native 64-bit programs on a fixed local drive. HCM verifies the serving process, checks for conflicting launch options and checks worker exit before a move. The helper reads option names from the serving process environment to detect overrides. An unreadable check blocks approval. For llama.cpp, use an absolute GGUF path or a local models directory in offline mode.

For a Windows Ollama Local assignment that needs cloud access disabled, review the account-wide change in the private terminal. Press **D** in the paired window to confirm or **N** to cancel. HCM saves the previous file privately beside `server.json` in `.ollama`. Restart the server, rescan and finish the review. The change remains after withdrawal. You can re-enable cloud in Ollama after removing the Local assignment.

Keep the window open. A new window needs a new code, but an unchanged server needs no new approval. A changed program does. A server that starts later appears in the window with its own confirmation. If the window names `localhostForwarding=false`, remove that line from `.wslconfig` and restart WSL.

The managed Desktop launcher supports the official Linux AppImage under WSLg. Native Windows Desktop is independent and outside managed launch in 0.1.0. Windows model pairing remains available.

## Troubleshooting

In the default UI use **Check again** for status and **Check recovery records** for unresolved work. The older screen names below refer to the preserved interface.

During setup HCM replaces the review with the current step and elapsed time. Downloads show bytes and a percentage when the total is known. Follow privileged setup in the password terminal. Closing a window does not confirm success. If verification is interrupted, rescan before repeating a change. An incomplete Desktop download starts again on retry.

If initial Hermes setup stops, wait for the installer to exit and open **Agents → Rescan** in the same Ubuntu account. Choose **Resume installation** and review the terminal action. Docker may download missing layers again. Keep the terminal open until setup finishes. Do not delete containers, volumes or installation records.

If the service was already installed, use **Review recovery**. Use **Review compatible service repair** for an existing installation or **Review protected setup** if initial setup stopped while installing the service. Follow the separate recovery instructions for retained data or interrupted maintenance.

| What you see | What to check |
| --- | --- |
| Request refused | Open the full URL printed by the current terminal, including the session token. |
| Terminal popup unavailable | Check that xterm is installed and starts in your graphical session. For WSL2, check WSLg. |
| Sudo policy refused | The development build supports the qualified Ubuntu classic sudo and sudo-rs password-required policies. It refuses passwordless or unverified policies. |
| Menu entry says HCM did not answer | Close the earlier HCM terminal window, then open the entry again. |
| Protected file service unavailable | Review the setup result in Agents and check the installed system service. |

Use **Checks → Activity → Download report** to export operation status without command arguments or configuration contents. From the installation directory, `./hermes-config-manager --report` writes the same report under `report/`.

Ubuntu package installs and the protected Hermes image download show their live command output in the administrator terminal. Keep it open until the operation finishes. Activity reports include the outcome, not a transcript of the terminal.

## Development

See [DEVEL.md](DEVEL.md) for local offline tests, CI qualification and the candidate ZIP.
Check the [Docker storage guidance](tests/README.md#docker-storage-for-the-pinned-hermes-image) before staging Hermes.
The development storage inspection reports logical bytes, including private folder ZIPs within their stores.
A running workload can change these totals. Shared bytes and incomplete categories need separate review.
Existing uninstall ZIPs can contain credentials and are unencrypted. Keep them private.

### Managed workflow previews

The replacement screens are still pending. The authenticated development operations are described in
[the test guide](tests/README.md#managed-workflows). Use disposable installations for qualification.
The existing Setup, Backup and recovery, and provider controls remain available.

Keeping data during removal preserves both homes, Library, Safe, the publication copy, folder assignments
and private archives. Reinstall with reuse to reattach them. Check recovery after an interruption.
Finish Desktop cleanup before deleting retained data. A purge also destroys private folder archives,
including the only copy of a folder. Copies in surviving backups can remain. External exports and
independent installations stay outside managed deletion. Deletion does not revoke provider access
or guarantee media sanitisation.

A portable ZIP includes both homes and the two original stores. HCM rebuilds the publication copy.
Only supported preferences transfer. Review the private list of omitted settings, excluded credentials
and inactive controls before approving. Files and chats can still contain secrets. Store the unencrypted
ZIP privately and restore only trusted files. Restoring replaces newer working data. Review local model
access separately, and sign in again before using a restored Cloud choice. Unsupported sign-in methods,
unknown fallbacks and imported automatic controls remain blocked. The legacy two-home restore can
restore saved credentials and never reconstructs purged stores.

If a restore stops, preserve the original ZIP and use the matching application version to inspect
recovery. Resume preparation with the same ZIP. After the generation switch begins, recovery uses
the recorded decision to reverse or finish it. If only activation remains, retry service activation.
Leave both environments stopped on an identity mismatch.


### Docker in Setup and Components

HCM installs Docker only after verifying clean absence. Docker details show the active and inactive container counts for the local engine when the owner can query it. **Unavailable** means the counts could not be verified. Docker uninstallation and replacement are outside HCM. If Ubuntu retains only the saved docker.io configuration, HCM shows the backup warning and a command the owner can copy for manual cleanup, then check again.

If only Ubuntu package or Snap inspection fails, Setup names the check. You can still review managed Hermes installation when the local engine answers with Server API 1.44 or later. Saved `docker.io` configuration can coexist with a responding Docker CE engine. Protected setup verifies the engine again. A Docker command alone cannot establish that an engine is installed.

For unfinished packages, run `dpkg --audit` to inspect the reported state. If `/run/docker.sock` is invalid, check the Docker service or Docker Desktop integration. Rescan after resolving the problem.
