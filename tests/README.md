# Test guide

Run commands from the checkout root. Use Python 3.12 or later and python3-yaml on Ubuntu. Run focused checks while editing; before committing or pushing run `./tests/offline.sh` with PowerShell 7 on `PATH` as `pwsh` or set `HCM_TEST_PWSH`. The offline tests use disposable directories and loopback listeners. They do not need a real model or credentials.

## Operations and recovery

Use Ubuntu 24.04, Node, Playwright Chromium and iproute2 with port 1234 free. Run as an ordinary user.

```sh
umask 022
PYTHONPATH=tests:. python3 -m unittest test_server test_application_update test_version_detection test_privilege test_local_launch test_managed_desktop test_managed_generations test_server_assignments
node --check hcm/app.js
node --check hcm/assignments.js
for suite in ui actions files model_loading; do PYTHONPATH=. python3 "tests/browser_$suite.py" || exit 1; done
```

The actions suite includes decision tests for component reviews, service update returns, session references and Local approval. Regression cases cover unavailable status, cancelled update returns, same-date snapshot selection, refusal and timeout handling, display recovery and Windows source settings. File tests hold a Safe upload while opening Cloud Imports, then verify navigation after the transfer closes. The installed upgrade tests check the older-service link and both uninstall choices. See [owner validation](../docs/owner-validation.md) for live terminal and ZIP checks.

### Three-tab entry

Short selections use `PYTHONPATH=. python3 tests/browser_manager.py A6` or a group name. Use `foundation` for expiry, target, cancellation and serial deadlines, `managed` for setup, sessions, providers, Windows help, both stores, installation permissions, upgrades and recovery, `storage` for totals, private boundaries, restore and deletion, and `package` for asset selection and dispatch cancellation. The `files` group exercises the explorer at both widths. Set `PYTHONPATH` to the extracted candidate instead to verify its assets. Run `node --check hcm/manager.js` alongside the preserved script. The short offline archive test checks both packaged selectors and session reuse.

For short first-install checks run `PYTHONPATH=. python3 tests/browser_manager.py first_install setup_guards setup_successor`. The first uses real workflow routes with simulated host discovery, private terminals and Desktop installation. The others cover refusals and pending reviews. Use `offline_recovery` for interrupted work after stale reads, and `A6 A8` for guidance in Managed Hermes and File System. Confirm password prompts and actual installation separately on disposable hosts.

The full browser run is long. The existing push job runs the new page from browser_ui.py in a child with HCM_UI unset, plus preserved suites. For candidate parity run all four unmodified baseline scripts from a separate tests directory with HCM_UI=preserved and PYTHONPATH pointing only at the extracted candidate. Use the same Chromium prerequisites above. Browser fixtures intercept private effects. The long installed files part opens and cancels a real default keep review before separately exercising protected removal. Other installed page checks use the preserved selector. Service and client outcomes cannot establish real operator interaction. See [owner validation](../docs/owner-validation.md#three-tab-candidate) for the long manual checks outside CI.

## Docker storage for the pinned Hermes image

Use a local, disposable Docker engine. Before a manual pull run `PYTHONPATH=. python3 tests/image_storage.py`.
The worker, installed Ubuntu and WSL2 harnesses and the corresponding vendor jobs check the Docker filesystem
before staging the image. Use overlay2 or overlayfs. Reserve at least 9 GiB free for a cold pull or 3 GiB
with the pin cached, plus space for other packages and fixtures. These are test budgets. VFS copies every parent
layer and the writable container tree, and exhausted a 32 GB volume on this pin. The guard refuses VFS before
pulling. It leaves the existing Docker daemon, other images and volumes alone.

For local diagnosis on VFS, install the verified `crane` CLI from google/go-containerregistry (tested with v0.20.6).
Run `PYTHONPATH=. python3 tests/local_vfs_policy.py` with at least 20 GiB free and 6 GiB available for temporary
files. This exports the pinned platform manifest once and imports a single disposable filesystem for isolated
Python probes. The helper removes its own image after the check. The merged image has a different image ID.
Only the original digest qualifies for the installed tests and CI. Do not use the merged copy to install HCM.

## CI actions

[App and managed service](../.github/workflows/app.yml) runs six independent short checks on devel pushes and pull requests targeting devel or main. These are `selection`, `offline`, `syntax`, `owner-checkers` (Ubuntu and Windows), `model-logic` and `windows-helper`. Diagnostic branches are excluded. A failed short check blocks the entire [selected graph](../.github/workflows/selected.yml).

Only the final trailer block of the pushed devel tip can select long jobs. Use one comma-separated list without spaces, for example `HCM-Long: browser,installed-ubuntu:recovery`. Use the exact job names below. Append a single part to each installed ID and a version to each sudo-policy ID, such as `sudo-policy:24.04`. A new push supersedes the prior candidate's long work even without a request. Check the event SHA, current devel head, selected parts and actual steps before accepting a result.

Real inference jobs require separate, explicit owner authorisation for each named job and a separate `HCM-Providers` trailer. Never combine the selectors. Missing exercises fail before acquisition. Use disposable CI hosts for installed tests. Routine and selected engineering jobs use synthetic model endpoints. Independent Hermes Desktop tests use the official stable feed.

## App and managed service

Run `PYTHONPATH=. python3 tests/browser_manager.py phase3b` for assignment review, cancellation and invalidation. The installed model-routing part also launches two synthetic Ubuntu listeners with the same model ID, checks real picker and chat delivery, then withdraws each listener. The synthetic lms command tests account and port binding. It cannot establish real vendor behaviour.

Platform procedures live in [local composite actions](../.github/actions/). The workflows own the gates, matrices, boot and step timeouts, and artifacts. Automatic long tests on devel are intentional.

The offline suite includes `PYTHONPATH=tests:. python3 -m unittest test_saved_removal test_retired_calls`. The removal fixture preserves a synthetic pre-retirement approval. The removable guard in test_retired_calls.py covers exercised lookups in its own process. An unexpected hit fails with `HCM_RETIRED_CALL` and the symbol. Keep normal package checks unguarded.

### Foundation

Only the six short checks above run by default. Installer, privilege, SSH, removal and integration jobs below require selection.

| Job | Coverage and command | Host |
| --- | --- | --- |
| `offline` | `python3 -m unittest discover -s tests -v` — HTTP, Desktop receipt and publication checks, Docker discovery, package dependency changes, persistence, security boundaries, model and filesystem fixtures | Ubuntu |
| `syntax` | `node --check hcm/app.js`, `node --check hcm/assignments.js`, `node --check hcm/manager.js` and `sh -n` on the launcher and each `tests/*.sh` | Ubuntu |
| `sudo-policy` | `./tests/sudo-policies-ubuntu.sh 24.04` and `./tests/sudo-policies-ubuntu.sh 26.04` — sudo and sudo-rs tickets, prompts and policies | Disposable Docker containers |
| `ubuntu-popup` | `./tests/run-ubuntu-popup.sh` — actual xterm password prompt and Docker package install | Disposable Docker container, Xvfb |
| `ssh-activation` | `./tests/ssh-ubuntu.sh` — OpenSSH installation, configuration and listeners | Disposable hosted Ubuntu only; replaces SSH |
| `legacy-gateway-removal` | `./tests/slice4-maintenance.sh` — approved selective removal through the packaged GUI | Disposable hosted Ubuntu only; provisions an account and unit |
| `owner-checkers` | `python tests/owner-checkers-ci.py` — validate checker reports against **historical pinned source**, not current app acceptance. No integration test depends on it | Ubuntu and Windows Server, full Git history |

### Integration (long)

| Job | Coverage and command | Host |
| --- | --- | --- |
| `browser` | `PYTHONPATH=. python tests/browser_<suite>.py` for `ui`, `actions`, `files` and `model_loading` — UI, previews, transfers, approval and retry. The actions suite includes browser_decisions.py for exact removal targets, terminal prompts, Docker readiness and package or socket remedies at both widths, Desktop comparisons, incident resolution, refused starts, lost replies, failed refreshes and rechecking interrupted updates and removals | Chromium/Playwright, free loopback port 1234 |
| `worker` | `./tests/qualify-vendor-installer.sh` traces ordinary requests for sudo; `PYTHONPATH=. python3 tests/workspace_mounts.py` verifies real bind permissions; `./tests/run-contained-kanban.sh` verifies dispatch and handoff | Ubuntu, Docker and pinned worker image |
| `installed-ubuntu` | `tests/run-installed-browser.sh --disposable <part>` for each part below, each on its own host | Fresh Ubuntu, rootful Docker, systemd and Xephyr |
| `installed-wsl` | The same parts under WSLg. `files` adds `--after-reboot`; `windows-relay` adds `tests/wsl_windows_foundation.py`: before installation, which servers are recognised at Windows' own addresses and what Cloud then reaches, opening the helper from Ubuntu, and the transfer pattern through WSL NAT. Then the paired helper with the installed service | Windows Server with real Ubuntu WSL2 |

### Installed parts (long)

For manual compatibility, `tests/run-installed-browser.sh --disposable failure-recovery` runs restore-reinstall then deletion-recovery on one fresh host. CI schedules only the independent parts. Compare complete job elapsed times within each platform, including setup. Use group timers to investigate imbalance and count retries separately.

Linux Desktop staging and installation on Ubuntu and WSL2 use the same Nous Research stable feed, not GitHub release metadata or credentials. The installer fetches the feed again before installing and rejects a changed release. Offline tests cover both architectures, request destinations, invalid metadata and changes after review. Windows Desktop uses its separate release receipt.

Selecting `installed-wsl:files` runs the file and distribution restart checks alongside `windows-startup` on separate machines. The Linux and native Windows responders need the same loopback ports. Both jobs must pass. To retry just the paired sign-in exercise use `HCM-Long: installed-wsl:windows-startup`.

Selecting `installed-ubuntu:recovery` or `installed-wsl:recovery` schedules **writer-recovery**, **cloud-recovery**, **model-routing**, **server-moves**, **cloud-routing** and **assignment-recovery** in parallel on that platform. WSL also schedules **windows-relay** and **windows-servers**. All selected parts must pass for full recovery. For a focused fix use the exact part, for example `HCM-Long: installed-wsl:model-routing`. A partial run cannot satisfy a phase gate. Do not combine an aggregate and one of its parts on the same platform. Manual `tests/run-installed-browser.sh --disposable recovery` still runs the Linux cases in sequence.

Ubuntu has nine independent parts and WSL has ten. Each part gets a fresh host. Only `upgrade-maintenance` installs the pinned older service. The timed groups within a job depend on earlier state. Retry the whole failed job on a fresh host, never an individual group, including model checks, refusals and failed backups.

| Part | Coverage |
| --- | --- |
| `files` | Interrupted setup, packaged File Browser, restart, interrupted policy, service drift, managed removal and reinstall |
| `upgrade-maintenance` | Mixed versions, interrupted upgrade and rollback, backup, storage and image migration, repair, post-migration model check, uninstall choices, cancellation, refusals and profile preservation |
| `restore-reinstall` | Restore from an independent portable ZIP before installing, recover interruptions, reinstall, exercise schedule controls and verify both stopped roles and assignments after deleting the second ZIP |
| `deletion-recovery` | Fresh install with empty backup inventory, backups-only reinstall and bulk deletion, then current install with synthetic profiles, documents in both stores and a prior backup; incomplete removal, failed backup, interrupted uninstall, reinstall, archive restoration and update recovery |
| `desktop` | `.github/actions/ubuntu-desktop` checks pinned Hermes entry points and Cloud routing, verifies the official Linux package against the stable feed and exercises Desktop against the pinned gateway HTTP listener | Ubuntu 24.04, Docker and Xvfb |
| `writer-recovery` | Ubuntu LM Studio approval and drift, Local writer pauses, owner inspection, detection and interrupted file transfer |
| `cloud-recovery` | Paused Cloud writer, provider terminal, network isolation and approved servers, verified crash cleanup and incident recovery |
| `model-routing` | Native server grants, default and named profiles, equal model names, session cleanup and withdrawal |
| `assignment-recovery` | Interrupt the installed assignment terminal after intent, drain, withdrawal, grant and service restart. Verify closed recovery and refusal of an obsolete review. |
| `cloud-routing` | Same-name models on two assigned Cloud servers, default and named profile delivery through the pinned CLI, model changes and withdrawal with saved settings. |
| `server-moves` | Staged Ollama restart, Local and Cloud delivery, worker tracking, paused writer recovery with retained assignments, alias refusal, single-server and idle-router llama.cpp assignments, authentication and offline withdrawal. Compiles a loopback-only C responder as the disposable owner so HCM can check the actual Linux executable, command and sockets. No inference software or weights are used. |
| `windows-startup` (WSL only) | Fresh installed service, paired ordinary Windows profile, Ollama template and two llama.cpp shortcuts, confirmation and offline reversal |
| `windows-servers` (WSL only) | Native Windows loopback fixtures for Ollama and llama.cpp. The paired helper must observe new processes and actual launch options. Uses the same installed assignment, refusal and delivery checks as `server-moves`. |
| `windows-relay` (WSL only) | Windows foundation before installation, two real Ubuntu fixture approvals and withdrawal, then paired helper delivery, restart, Windows approval and Cloud with the helper connected and closed. Finally the disposable hosted runner reboots with `networkingMode=none`, verifies both refusals, withdraws the Windows approval and runs Local with an Ubuntu server |

## Models and vendor software

### Foundation

| Job | Coverage and command | Host |
| --- | --- | --- |
| `model-logic` (short) | `python3 -m unittest` on the model, vendor and Desktop modules named in the workflow. `offline` also runs them | Ubuntu |
| `windows-helper` (short) | `./tests/windows-offline.ps1` and `python tests/windows_model_route.py` — helper, native process checks and the paired connection | Windows Server, Windows PowerShell 5.1 |
| `ubuntu-installers` (long) | `sh tests/installed-progress.sh` — interrupt and retry the Desktop download | Disposable Ubuntu |
| `wsl-installers` (long) | The same installer test in WSL2 | Windows Server with real Ubuntu WSL2, clean disk |

### Integration (long)

| Job | Coverage and command | Host |
| --- | --- | --- |
| `desktop` | Rejected token, Desktop clients, Kanban, Local and Cloud switching, publication, Local settings, restart, provider drift and reconnect |
| `linux-studio`, `windows-studio-wsl` | LM Studio with the official AppImage or signed Windows installer | Ubuntu or Windows with WSL2 |
| `linux-ollama`, `windows-ollama-wsl` | Ollama CPU release | Ubuntu or Windows with WSL2 |
| `linux-llama-cpp`, `windows-llama-cpp-wsl` | llama.cpp CPU release | Ubuntu or Windows with WSL2 |

`test_selection` and `test_provider_model` use offline release metadata, synthetic model files and disposable command boundaries. The Studio driver reviews the installed server in both authentication modes. The Ollama and llama.cpp drivers use a fresh installed owner and restart the vendor outside HCM before a grant or move. The CPU model must match its published revision, size and SHA-256. These scripts are for disposable hosted runners only. Each opt-in job checks that its exercise exists before provisioning. Studio checks the current startup labels and idle loading. The native drivers check startup reversal before exercising role changes. Windows Ollama uses the verified setup release for its installed shortcut template. No ordinary job runs those acquisitions.

The installed files jobs run `installed_startup.py` with synthetic listeners, actual user manager restarts and service link read-back. WSL also runs `windows_startup.py` using a disposable console, the paired helper and synthetic binaries. It checks startup entries in the test account, then withdraws them after listener exit. Only the WSL job verifies the distribution boot event. The upgrade checks reject user unit overrides. Run `tests/browser_manager.py phase3c` to exercise startup reviews and keyboard return in the default layout. The preserved layout is covered by `browser_actions.py`.

## Retired macOS feasibility experiment

The hosted workflow and its Ubuntu prerequisite are retired. The historical scripts remain for reference.
Run `python3 tests/macos_feasibility_checks.py` for the simulated checks only. The experiment requires
a disposable hosted Mac and does not qualify HCM.

## Cloud boundary

These checks use synthetic traffic and the installed app's own `hcm/cloud_boundary.py`. A refusal counts only when an unprotected container gets through.

| Check | Class | Command and host |
| --- | --- | --- |
| `cloud_boundary_proof.py` | Short | `sudo HCM_DISPOSABLE=1 python3 tests/cloud_boundary_proof.py` on a disposable Linux host with Docker. It covers private addresses, approved servers and their expiry, setup containers, recognising Ollama and llama.cpp, ports reserved for Local, and delivery to one approved Windows address, with network namespaces standing in for Windows and the LAN and `product_fixture.py` for the servers. It flushes the firewall, so restart Docker afterwards. Set `HCM_PROOF_IMAGE` to use the pinned Hermes image |
| `cloud_boundary_service.py` | Short | `sudo HCM_DISPOSABLE=1 python3 tests/cloud_boundary_service.py` on a disposable host with systemd 254 or later. It proves that systemd keeps the table across stop, crash, reload and an interrupted restart, with the product's unit settings |
| `wsl-cloud-boundary.sh` | Manual | `bash tests/wsl-cloud-boundary.sh` as an ordinary user in Ubuntu on Windows 11 with WSL2, in NAT or mirrored mode, and LM Studio's server running in Windows. It stops before testing if its receiver cannot start or nothing in Windows listens on port 1234. It removes its temporary Docker objects and firewall table, and saves `report/wsl-cloud-boundary.txt` with network addresses relabelled |

## Cloud network trial

A long manual test of the planned Cloud network protection. It uses its own copy of the rules and a stand-in for the protected service, so it does not test the installed app. Run it on Windows 11 with WSL2 in mirrored mode. Keep both files in one folder and use an administrator PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File .\wsl-f1-trial.ps1
```

This trial predates NAT-only support and belongs to a separate objective. HCM itself no longer supports mirrored mode.

`wsl-f1-trial.ps1` creates a separate Ubuntu named `HCM-F1-Trial`, runs `f1_trial.py` in it and saves a JSON result. It refuses to start while another WSL distribution is running, because they share one network. It downloads the approved Hermes image, but never starts Hermes or uses a home or sign-in.

| Option | Effect |
| --- | --- |
| `-Quick` | Uses a small local image instead of the Hermes image |
| `-VpnService HOST:PORT` | Asks you to connect your VPN, then checks that Cloud cannot reach that service. Use only a VPN and service you may test |
| `-Remove` | Deletes the trial Ubuntu |

Each check needs an unprotected control to arrive before a refusal counts. `PASS` held, `FAIL` did not hold, `LIMIT` is an accepted limit, and `INVALID` or `NOT RUN` proves nothing. The accepted limits are:

- Public addresses that a full-tunnel VPN leaves outside itself can stay reachable until the next check, about five seconds.
- A service on a public address behind your own router looks like a public website. This computer cannot tell them apart, so the trial does not test it.

## Additional manual probes

These do not run on an ordinary push. Use only authorized disposable environments. Physical Windows 11, interactive owner checks and real credentials remain separate; see [owner validation](../docs/owner-validation.md).

The optional `tests/contained_routes.py` probe runs inside a disposable Hermes container as UID 10000. It expects a disconnected network namespace, managed settings with dispatch disabled, a selected server and model on the assigned loopback port, and an authenticated gateway on 8675. Pass the IPv4 address of the independent fixture receiver listening on 8080. Check the receiver from a connected control before and after the probe. Keep test credentials and model files outside this repository.

A live Linux vendor test is also available as `PYTHONPATH=. python3 tests/vendor_inference_live.py --help`. Configure the vendor to require authentication and listen on IPv4 loopback, then load a single model. Use a dedicated API token. Linux LM Studio process review takes the SHA-256 of its running executable. The Windows helper's connection is tested by `tests/windows_model_route.py`, which runs the real helper on Windows and the same helper code with replaced process lookups on Linux. Use `--powershell` for a specific PowerShell executable.

The native Desktop chat check uses the actual upstream Hermes Light renderer with a separately authenticated, contained gateway and a synthetic inference receiver. For a disposable native client launched with Chromium debugging on loopback, run `node tests/native_desktop_chat.cjs http://127.0.0.1:9223 http://127.0.0.1:9120`. Set `HCM_DESKTOP_PLAYWRIGHT` to a Playwright module path if it lives in the upstream checkout. The disposable dev renderer must have an exact origin explicitly allowed by its fixture gateway. Keep Chromium debugging off in an ordinary client. The installed-service test also launches a deterministic client through HCM's ordinary Linux Desktop launcher and its isolated network. It exercises dashboard authentication and WebSocket upgrade through the selected contained runtime. Install bubblewrap, Xvfb and xauth for this check. On the disposable Ubuntu GitHub runner, CI loads `tests/apparmor/bwrap` for the system Bubblewrap binary so it can bring up loopback inside its private network namespace.


Docker decision checks cover clean absence, interrupted or uncertain discovery, the copy-only residual configuration case, engine-wide counts, retired removal requests and isolated non-Docker package transactions. The Ubuntu popup expects the guarded install command and still exercises real authentication and installation.

## Managed workflows

Run the short Python fixtures through the offline suite. Run the compatibility check against the
pre-change package with `PYTHONPATH=/path/to/previous/package python3 -B tests/retention_compatibility.py`.
Use an ordinary owner. The check compares files before and after each rejected legacy write.

For interactive checks on a disposable installation, run `python3 tests/workflow_client.py` and
enter the private session URL at the hidden prompt. The test client stays outside the package.
For an individual operation use `WorkflowClient` from that module with the same hidden input.
Its `managed(operation, approve, **fields)` calls the authenticated plan, apply and result routes.
The callback must show the exact plan and obtain the owner's consent. Never put a session URL,
key, terminal response, server file path or login material in scripts, arguments or logs.

| Operation | Review and expected outcome |
| --- | --- |
| `workflow("setup", approve)` or `workflow("upgrade", approve)` | Review missing prerequisites, verified components and interruptions. After HCM replacement use the new session and read `workflow/result`. Cancel or approve with the new code only. |
| `inspect-recovery`, `inspect-storage` | Compare protected state, locations and totals. Unknown or incomplete items require inspection. |
| `remove-managed`, `reinstall` | Supply the current reference and explicit `removalMode="keep"` or `choice="reuse"`. For backups-only use fresh or a verified legacy ZIP ID. |
| `portable-create`, `portable-export` | Use LIST or SUMMARY for private review. Choose REVIEW for a full export or CONTROLS for a private hook and plugin ZIP. Export by backup ID to a new owner file. Compare the digest and size. |
| `portable-inspect`, `portable-restore`, `portable-recover` | Choose a managed backup ID or select the external file in the private terminal. Verify both roles stay stopped, schedules are paused, hooks and plugins stay inactive, skills and scripts are restored and old sign-in fails. |
| `delete-backup`, `delete-backups`, `delete-retained`, `delete-all` | Supply a backup ID only for one item. Inspect the entire list in the terminal. Cancel first. Compare all survivors after approval. |
| `cloud-add-openrouter`, `cloud-select-default` | Use the Cloud provider reference and exact profile. Only the first operation contacts OpenRouter for key verification. Use an authorised disposable key outside CI. Check the staged switch only between registered custom choices. Use Hermes Desktop to add providers B and C, select each and return to A. |
| `assign-servers` | Use the current server review and only changed assignments. Pair Windows privately. Verify LM Studio is Local only, Ollama and llama.cpp moves require a restart, and withdrawal works offline. |

The long installed files, restore-reinstall and deletion-recovery jobs exercise keep and reuse, portable restore,
legacy survivor recovery and deletion with disposable data. Restore-reinstall checks the private
controls export, grouped exclusions, interruption before and after staging, the first approved
launch of each gateway and the scheduler's positive control. Recovery holds an authenticated
download open during Stop and probes unverified loopback claims from another account. Desktop
uses the official app and a confined client for authenticated provider requests. The provider
buttons and live credentials still need owner checks. Upgrade-maintenance runs
`installed_self_update.py` against two complete packages and intercepts release transport outside
the application. The Ubuntu and WSL2 jobs require real systemd and Docker. The isolated vendor
Desktop probes use synthetic data without live provider credentials. Follow the owner checks for
fresh sign-in and native engine evidence.

### Advanced controls

Run `PYTHONPATH=. python3 tests/browser_manager.py phase3d` for the short disposable Chromium checks of dispatch, verified folder text, clipboard handling, navigation and diagnostics. No protected write or vendor is required. The managed group includes it. Run `PYTHONPATH=tests:. python3 -m unittest test_managed_folders.FolderEvidenceTests test_discovery test_managed_guard.MaintenanceTest.test_policy_edit_bound_to_exact_environment_and_profile_generation` for descriptor, record and policy fixtures.

On devel the long `installed-wsl:files` selection includes separate native sign-in and WSL reboot jobs. The former uses a disposable standard Windows account and private pipes to the runner’s registered distribution. The files jobs check installed protected guidance. Restore and reinstall exercise real policy edits and stale references. Deletion recovery checks archived dispatch against the restored roles. Desktop checks the effective worker path. Use only disposable hosts with the permissions described above. A skipped part, unconfirmed outcome or failed verification leaves the corresponding gate open.
