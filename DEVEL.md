# Development

Cloud Hermes must not have access to Local Safe. Library publication remains one-way, from Cloud Library to an independent read-only copy for Local Hermes. HCM must preserve the owner's Docker access without granting Docker access to either managed agent.

Every user-facing error must either provide an actionable resolution, direct the user to the relevant HCM functionality, or explain why automatic resolution is unsafe and identify the appropriate recovery procedure.

Use Python 3.12 or later on supported Ubuntu. Run `python3 -m unittest discover -s tests -v` and `node --check hcm/app.js`. The offline suite binds a loopback server and uses disposable directories.

With Docker available, `./tests/run-ubuntu-popup.sh` launches the production GUI under Xvfb as a disposable non-root user. The fixture uses an ephemeral password in the actual xterm prompt and checks Docker package installation with classic sudo. Run `./tests/sudo-policies-ubuntu.sh` for the policy cases, including the Ubuntu 24.04 sudo-rs 0.2.2 terminal and ticket checks. The containers are removed on exit.

Run `./tests/sudo-policies-ubuntu.sh 26.04` for Ubuntu 26.04's default sudo-rs 0.2.13 policy and ticket checks.

## Full hosted qualification

Use **Actions → Foundation checks → Run workflow** and select the candidate branch once the workflow is on the default branch. Before then, run an existing revision on demand without changing its commit. From a current checkout use a unique qualification branch pointing at the revision.

```sh
git fetch origin devel
git push origin "origin/devel:refs/heads/qualify/wsl-full-$(date -u +%Y%m%d%H%M%S)"
```

Alternatively include `[qualify full]` in a planned devel commit. Use just one trigger. Ordinary devel pushes keep their existing scope.

The full run covers the browser suites, owner checker fixtures, policy, confinement, maintenance, vendor installs and the packaged Desktop and file tests. Ubuntu and Windows Server 2025 with Ubuntu WSL2 exercise both roles, mixed versions and timed writer pauses. A separate WSL2 runner checks real Windows vendors. Compare the installed ZIP digests and download the Ubuntu ZIP and checksum from **installed-candidate**. These jobs never publish a release. Windows 11, physical interaction and the owner pass remain separate. Native Windows Desktop is deferred.

## Browser checks

With Python Playwright and Chromium installed, run these from the checkout root.

```sh
PYTHONPATH=. python3 tests/browser_ui.py
PYTHONPATH=. python3 tests/browser_actions.py
PYTHONPATH=. python3 tests/browser_files.py
```

The first exercises the loopback server, environment views, model-source selection, reload, reports and narrow screens. The second intercepts change previews to verify the action and its target. The File Browser fixture goes through the local HTTP and protected Unix-socket requests with disposable stores. Use the Ubuntu popup fixture for actual sudo authentication.

With loopback port 1234 free, run `PYTHONPATH=. python3 tests/browser_model_loading.py` for the Local load, retry, Cloud stop and approval journeys. It uses disposable vendor processes, a simulated password terminal and simulated managed environments and Desktop. Chromium exercises the real HCM load and approval endpoints.

On a fresh disposable Ubuntu 24.04 host or WSL2 distro with systemd, rootful Docker, Playwright and Chromium, run `sudo tests/run-installed-browser.sh --disposable`. Set `HCM_BROWSER_PYTHON` to the absolute path of the Python interpreter with Playwright installed when it is outside the default environment. The test installs the packaged service, launches the ZIP as an ordinary account, and exercises both stores through Chromium. It checks interrupted replacement, persistence after a service restart, and refusal to start with a pending policy transaction. The `[qualify installed browser]` push flag runs the same check on GitHub-hosted Ubuntu and real Ubuntu WSL2 on Windows Server. Use a `qualify/wsl-*` branch to run before advancing `devel`. The WSL2 job uses the WSLg Wayland socket for Desktop, verifies the original files after a new kernel boot, and sends inference from the contained runtime through the paired native Windows relay.

For mixed versions, set `HCM_TEST_COMPAT_SOURCE` to the approved older application checkout on a fresh disposable host. The same script tests the current UI with the installed older service, interrupts activation and verifies rollback to the older package, unit and data. It then applies the reviewed service update and tests the older UI with the current service. Use `[qualify ubuntu browser] [qualify mixed versions]` for the hosted Ubuntu run.

With the local Docker engine and the `ubuntu:24.04` image available, run `PYTHONPATH=. python3 tests/workspace_mounts.py` as a regular user. It mounts only a disposable workspace and checks both allowed and refused file operations for each provider group.

## Test cadence

Run the full offline checks locally before each commit. Use `./tests/offline.sh` with PowerShell 7 available as `pwsh` or set `HCM_TEST_PWSH` to its executable. Routine CI sets `HCM_SKIP_MODEL_TESTS=1`. The separate v4 vendor qualification uses the actual llmster runtime and GGUF model. Native Windows CI also exercises the helper logic under Windows PowerShell 5.1.

Use `[qualify production desktop]` together with `[qualify installed browser]` to stage the official Linux release for the packaged Ubuntu and WSL2 launch tests. The hosted Ubuntu run uses a private Xephyr display and captures the disposable Desktop chat result. `[qualify desktop inputs]` checks the Linux package, the Windows release receipt and effective policy with the pinned Agent. `[qualify real vendor]` runs the actual llmster installer and public Qwen2.5 CPU generation on disposable Ubuntu. The real-vendor smoke check is independent of dedicated-token qualification.

Routine pushes and pull requests run offline CI. Run the heavier Ubuntu checks for the candidate slice revision only. Until the workflow reaches the default branch, include `[qualify slice 1]` in the selected `devel` commit message to run them. Use `[qualify gateway]` for the retired host route checks and the active contained Hermes worker or `[qualify sudo]` for the policy fixtures. The contained worker and sandbox checks download their pinned images. Use `[qualify slice 4]` for the disposable system gateway removal and popup check on Ubuntu. That job uses a small service fixture.

Build a local candidate with `python3 tools/build-zip.py /tmp/hermes-config-manager.zip`. The archive uses an explicit file list and excludes private inputs.

## Candidate and release

A pull request from `devel` to `main` builds the installable candidate and uploads its SHA-256 with the ZIP. The job uses the short offline suite and checks the extracted launcher. Use disposable infrastructure for vendor installation tests. Record unavailable vendor paths separately from the fixtures that exercise their security properties.

Before merging a release PR, record owner acceptance against the candidate digest and set the approved release version and licence. The merge workflow compares the resulting ZIP byte for byte with the tested PR artifact and publishes it with the Windows helper only when all release checks pass.

## Isolation validation

See the [v3 matrix](docs/owner-validation.md#isolated-cloud-and-local-hermes-v3). Run the managed tests with `python3 -m unittest discover -s tests -p 'test_managed*.py'`. The browser action test covers both environment selections, reviewed backup, scoped key removal and dispatch, including the empty list.

The optional `tests/contained_routes.py` probe runs inside a disposable Hermes container as UID 10000. It expects a disconnected network namespace, managed settings with dispatch disabled, the loopback model channel on port 1123, and an authenticated gateway on 8675. Pass the IPv4 address of the independent fixture receiver listening on 8080. Check the receiver from a connected control before and after the probe. Keep test credentials and model files outside this repository.

Run `./tests/run-contained-kanban.sh` with a disposable Docker engine to exercise the native Hermes worker through the Local model bridge. The test requires that an empty dispatch list skips the task, then admits the named profile and verifies a completed handoff from its session. The model is deterministic, and the agent runs with loopback only. Set `HCM_TEST_HERMES_IMAGE` to test a locally imported copy of the pinned image.


The installed browser harness also invokes `tests/installed_maintenance.py --disposable` after service setup. It checks all five stores, restores a prior dispatch policy, refuses a corrupt snapshot, changes the storage generation, and recovers from process loss during storage and image switches. The equivalent manifest migration rechecks the pinned image content and preserves both environments' files. Run the harness on a disposable Ubuntu or WSL2 host. The `[qualify installed browser]` push flag runs it on both GitHub runners.

It then runs `tests/installed_lifecycle.py --disposable OWNER PACKAGE`. This permanently deletes both homes. It checks deletion with staged and archived generations, interrupted uninstalls, exact restoration from an older ZIP, automatic update restoration, rollback and cancelled-update deletion. PACKAGE is the extracted candidate and OWNER the ordinary account that installed it.

Run `sudo python3 tests/installed_model_route.py --disposable OWNER` after provisioning the protected service on a disposable Ubuntu or Ubuntu WSL2 host. The installed browser runner does this automatically. The test makes both vendor protocol fixtures listen from separate owner processes, approves each Local route in a terminal, verifies a synthetic generation through the running container, rejects a different model, and checks that model drift stops the environment. The vendor binaries and their model files are outside the fixture.

A live Linux vendor test is also available as `PYTHONPATH=. python3 tests/vendor_inference_live.py --help`. Configure the vendor to require authentication and listen on IPv4 loopback, then load a single model. Use a dedicated API token. Linux LM Studio process review takes the SHA-256 of its running executable. The Windows helper has a separate transport test in `tests/windows_model_route.py`. Use `--powershell` for a specific PowerShell executable. Linux uses the same SslStream relay with a fixture for Windows process inspection. Windows uses native listener inspection. The installed WSL2 CI job uses a loopback-only SSH forward over WSL NAT to exercise the native endpoint through the protected service on hosted Windows Server. The test forward carries the existing TLS pairing and inference traffic to the native helper.

The native Desktop chat check uses the actual upstream Hermes Light renderer with a separately authenticated, contained gateway and a synthetic inference receiver. For a disposable native client launched with Chromium debugging on loopback, run `node tests/native_desktop_chat.cjs http://127.0.0.1:9223 http://127.0.0.1:9120`. Set `HCM_DESKTOP_PLAYWRIGHT` to a Playwright module path if it lives in the upstream checkout. The disposable dev renderer must have an exact origin explicitly allowed by its fixture gateway. Keep Chromium debugging off in an ordinary client. The installed-service test also launches a deterministic client through HCM's ordinary Linux Desktop launcher and its isolated network. It exercises dashboard authentication and WebSocket upgrade through the selected contained runtime. Install bubblewrap, Xvfb and xauth for this check. On the disposable Ubuntu GitHub runner, CI loads `tests/apparmor/bwrap` for the system Bubblewrap binary so it can bring up loopback inside its private network namespace.
