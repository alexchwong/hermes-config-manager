# Test guide

Run commands from the checkout root. Use Python 3.12 or later on Ubuntu. Run focused checks while editing; before committing or pushing run `./tests/offline.sh` with PowerShell 7 on `PATH` as `pwsh` or set `HCM_TEST_PWSH`. The offline tests use disposable directories and loopback listeners. They do not need a real model or credentials.

## Operations and recovery

Use Ubuntu 24.04, Node, Playwright Chromium and iproute2 with port 1234 free. Run as an ordinary user.

```sh
umask 022
PYTHONPATH=tests:. python3 -m unittest test_server test_application_update test_version_detection test_privilege test_local_launch test_managed_desktop test_managed_generations
node --check hcm/app.js
for suite in ui actions files model_loading; do PYTHONPATH=. python3 "tests/browser_$suite.py" || exit 1; done
```

The actions suite includes decision tests for component reviews, service update returns, session references and Local approval. Regression cases cover unavailable status, cancelled update returns, same-date snapshot selection, refusal and timeout handling, display recovery and Windows source settings. File tests hold a Safe upload while opening Cloud Imports, then verify navigation after the transfer closes. The installed upgrade tests check the older-service link and both uninstall choices. See [owner validation](../docs/owner-validation.md) for live terminal and ZIP checks.

## CI actions

Every push to `devel` runs the app and vendor workflows in full. The macOS feasibility workflow runs only its short job. Commit messages do not select tests. Integration jobs start after their prerequisites pass. PRs targeting `devel` or `main` run foundation checks only. Diagnostic branches (`diag/*`) are excluded.

| Action | Area |
| --- | --- |
| [App and managed service](../.github/workflows/app.yml) | The HCM app, privileges, stores, isolation and the installed service |
| [Models and vendor software](../.github/workflows/vendors.yml) | Real LM Studio, llmster and Hermes Desktop: installation, routing and generation |
| [macOS feasibility](../.github/workflows/macos-feasibility.yml) | An experiment separate from the app: a disposable ARM64 Linux guest under QEMU on a hosted Mac |

For diagnostics, use **Run workflow** and select integration groups. Foundation checks still run. A newer push cancels superseded runs. Inspect the first failed step and available `diagnostics-*` artifacts before rerunning only the affected jobs.

Use disposable CI hosts, not a workstation, for installed and vendor tests. Vendor jobs download real software and the small Qwen2.5 0.5B model. They do not authorize paid services or personal credentials.

## App and managed service

### Foundation

| Job | Coverage and command | Host |
| --- | --- | --- |
| `offline` | `python3 -m unittest discover -s tests -v` — HTTP, Desktop receipt and publication checks, Docker discovery, package dependency changes, persistence, security boundaries, model and filesystem fixtures | Ubuntu |
| `syntax` | `node --check hcm/app.js` and `sh -n` on the launcher and each `tests/*.sh` | Ubuntu |
| `sudo-policy` | `./tests/sudo-policies-ubuntu.sh 24.04` and `./tests/sudo-policies-ubuntu.sh 26.04` — sudo and sudo-rs tickets, prompts and policies | Disposable Docker containers |
| `ubuntu-popup` | `./tests/run-ubuntu-popup.sh` — actual xterm password prompt and Docker package install | Disposable Docker container, Xvfb |
| `ssh-activation` | `./tests/ssh-ubuntu.sh` — OpenSSH installation, configuration and listeners | Disposable hosted Ubuntu only; replaces SSH |
| `legacy-gateway-removal` | `./tests/slice4-maintenance.sh` — approved selective removal through the packaged GUI | Disposable hosted Ubuntu only; provisions an account and unit |
| `owner-checkers` | `python tests/owner-checkers-ci.py` — validate checker reports against **historical pinned source**, not current app acceptance. No integration test depends on it | Ubuntu and Windows Server, full Git history |

### Integration

| Job | Coverage and command | Host |
| --- | --- | --- |
| `browser` | `PYTHONPATH=. python tests/browser_<suite>.py` for `ui`, `actions`, `files` and `model_loading` — UI, previews, transfers, approval and retry. The actions suite includes browser_decisions.py for exact removal targets, terminal prompts, Docker readiness and package or socket remedies at both widths, Desktop comparisons, incident resolution, refused starts, lost replies, failed refreshes and rechecking interrupted updates and removals | Chromium/Playwright, free loopback port 1234 |
| `worker` | `./tests/qualify-vendor-installer.sh` traces ordinary requests for sudo; `PYTHONPATH=. python3 tests/workspace_mounts.py` verifies real bind permissions; `./tests/run-contained-kanban.sh` verifies dispatch and handoff | Ubuntu, Docker and pinned worker image |
| `installed-ubuntu` | `tests/run-installed-browser.sh --disposable <part>` for each part below, each on its own host | Fresh Ubuntu, rootful Docker, systemd and Xephyr |
| `installed-wsl` | The same parts under WSLg. `files` adds `--after-reboot`; `recovery` adds `tests/windows_model_route.py --installed-wsl` | Windows Server with real Ubuntu WSL2 |

### Installed parts

Linux Desktop staging and installation on Ubuntu and WSL2 use the same Nous Research stable feed, not GitHub release metadata or credentials. The installer fetches the feed again before installing and rejects a changed release. Offline tests cover both architectures, request destinations, invalid metadata and changes after review. Windows Desktop uses its separate release receipt.

Each platform runs five independent parts on fresh hosts. Only `upgrade-maintenance` installs the pinned older service. The timed groups within a job depend on earlier state. Retry the whole failed job on a fresh host, never an individual group, including model checks, refusals and failed backups.

| Part | Coverage |
| --- | --- |
| `files` | Interrupted setup, packaged File Browser, restart, interrupted policy, service drift, managed removal and reinstall |
| `upgrade-maintenance` | Mixed versions, interrupted upgrade and rollback, backup, storage and image migration, repair, post-migration model check, uninstall choices, cancellation, refusals and profile preservation |
| `failure-recovery` | Current install with synthetic profiles, documents in both stores and a prior backup; incomplete removal, failed backup, interrupted uninstall, reinstall, archive restoration and update recovery |
| `desktop` | Rejected token, Desktop clients, Kanban, Local and Cloud switching, publication, Local settings, restart, provider drift and reconnect |
| `recovery` | Writer pause timing, LM Studio routing, paused Local and Cloud writers, Cloud provider terminal and service loss |

## Models and vendor software

### Foundation

| Job | Coverage and command | Host |
| --- | --- | --- |
| `model-logic` | `python3 -m unittest` on the model, vendor and Desktop modules named in the workflow. `offline` also runs them | Ubuntu |
| `windows-helper` | `./tests/windows-offline.ps1` and `python tests/windows_model_route.py` — helper, native listener and paired relay | Windows Server, Windows PowerShell 5.1 |
| `ubuntu-installers` | `sh tests/installed-progress.sh` — interrupted and completed Desktop download, then the vendor llmster installer in xterm. Downloads about 1 GB | Disposable hosted Ubuntu only |
| `wsl-installers` | The same installer test in WSL2 | Windows Server with real Ubuntu WSL2, clean disk |

### Integration

| Job | Coverage and command | Host |
| --- | --- | --- |
| `desktop` | Rejected token, Desktop clients, Kanban, Local and Cloud switching, publication, Local settings, restart, provider drift and reconnect |
| `linux-llmster` | `bash tests/qualify-real-llmster.sh` — actual HCM installer and CPU generation | Ubuntu |
| `linux-studio` | `tests/qualify_real_studio.py --headless` with pinned vendor enabled — Studio, headless transition, authentication and installed routing | Ubuntu, Docker and Xvfb |
| `windows-llmster` | `./tests/windows-vendor.ps1 -Vendor llmster` — fresh standalone installation and generation | Windows Server |
| `windows-vendors-wsl` | Installed harness `--install-only` and `./tests/windows-vendor.ps1 -Vendor studio` — both native authenticated providers and installed relay | Windows Server with real Ubuntu WSL2 |

## macOS feasibility

An experiment to decide whether software emulation is a usable route to macOS support. It tests neither the app nor its isolation.

| Job | Length | Coverage and command | Host |
| --- | --- | --- | --- |
| `short` | Short, every push | `python3 tests/macos_feasibility_checks.py` — outcome rules, unknown times, cleanup and evidence filtering with a simulated guest, and the turn checks with a scripted agent | Ubuntu |
| `experiment` | Long, manual, up to 60 minutes | `python3 tests/macos_feasibility.py` — stage A boots a pinned Ubuntu guest twice under QEMU TCG. Stage B installs the Hermes source revision HCM pins and times six real file reads through `tests/macos_feasibility_probe.py` and a scripted model | Hosted ARM64 Mac |

To start the experiment, open Actions → **macOS feasibility · Re-run all jobs** → the run for the exact commit → **Re-run all jobs**. Any re-run of that workflow starts it, so never automate its retries. To repeat it, re-run the same run again for a fresh Mac. A newer push cancels it: discard that attempt, wait for the newer short job, then re-run the original commit.

Read the run summary, or `result.json` in the `macos-feasibility-<attempt>` artifact. Boot times run from starting QEMU to a verified ordinary session, including cloud-init. Installation time includes downloads. Agent start-up is the time to import and construct the agent, separate from the first call. The estimated first answer after a restart adds repeat boot, agent start-up and first call. It leaves out installation, other setup and real model generation. A time that was not measured is `unknown`. After a failure, the report keeps every good result before it and shows how long the failed step ran. The job log shows each step as it runs, then the same report.

| Result | Meaning |
| --- | --- |
| `PASS` | Every check and time of that stage is present |
| `FAIL` | A check failed, execution broke or a step used up its time. A timeout alone does not show an outage |
| `BLOCKED` | Separate evidence shows that a host, tool or download was unavailable |
| `NOT RUN` | The stage never started |

The job is green only when both stages pass and cleanup is complete.

## Cloud network trial

A long manual test of the planned Cloud network protection. It uses its own copy of the rules and a stand-in for the protected service, so it does not test the installed app. Run it on Windows 11 with WSL2 in mirrored mode. Keep both files in one folder and use an administrator PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File .\wsl-f1-trial.ps1
```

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

The optional `tests/contained_routes.py` probe runs inside a disposable Hermes container as UID 10000. It expects a disconnected network namespace, managed settings with dispatch disabled, the loopback model channel on port 1123, and an authenticated gateway on 8675. Pass the IPv4 address of the independent fixture receiver listening on 8080. Check the receiver from a connected control before and after the probe. Keep test credentials and model files outside this repository.

A live Linux vendor test is also available as `PYTHONPATH=. python3 tests/vendor_inference_live.py --help`. Configure the vendor to require authentication and listen on IPv4 loopback, then load a single model. Use a dedicated API token. Linux LM Studio process review takes the SHA-256 of its running executable. The Windows helper has a separate transport test in `tests/windows_model_route.py`. Use `--powershell` for a specific PowerShell executable. Linux uses the same SslStream relay with a fixture for Windows process inspection. Windows uses native listener inspection. The installed WSL2 CI job uses a loopback-only SSH forward over WSL NAT to exercise the native endpoint through the protected service on hosted Windows Server. The test forward carries the existing TLS pairing and inference traffic to the native helper.

The native Desktop chat check uses the actual upstream Hermes Light renderer with a separately authenticated, contained gateway and a synthetic inference receiver. For a disposable native client launched with Chromium debugging on loopback, run `node tests/native_desktop_chat.cjs http://127.0.0.1:9223 http://127.0.0.1:9120`. Set `HCM_DESKTOP_PLAYWRIGHT` to a Playwright module path if it lives in the upstream checkout. The disposable dev renderer must have an exact origin explicitly allowed by its fixture gateway. Keep Chromium debugging off in an ordinary client. The installed-service test also launches a deterministic client through HCM's ordinary Linux Desktop launcher and its isolated network. It exercises dashboard authentication and WebSocket upgrade through the selected contained runtime. Install bubblewrap, Xvfb and xauth for this check. On the disposable Ubuntu GitHub runner, CI loads `tests/apparmor/bwrap` for the system Bubblewrap binary so it can bring up loopback inside its private network namespace.


Docker decision checks cover clean absence, interrupted or uncertain discovery, the copy-only residual configuration case, engine-wide counts, retired removal requests and isolated non-Docker package transactions. The Ubuntu popup expects the guarded install command and still exercises real authentication and installation.
