# Development

Use Python 3.12 or later on supported Ubuntu. Run `python3 -m unittest discover -s tests -v` and `node --check hcm/app.js`. The offline suite binds a loopback server and uses disposable directories.

With Docker available, `./tests/run-ubuntu-popup.sh` launches the production GUI under Xvfb as a disposable non-root user. The fixture uses an ephemeral password in the actual xterm prompt and checks Docker package installation with classic sudo. Run `./tests/sudo-policies-ubuntu.sh` for the policy cases, including the Ubuntu 24.04 sudo-rs 0.2.2 terminal and ticket checks. The containers are removed on exit.

## Browser checks

With Python Playwright and Chromium installed, run these from the checkout root.

```sh
PYTHONPATH=. python3 tests/browser_ui.py
PYTHONPATH=. python3 tests/browser_actions.py
```

The first exercises a loopback server and disposable home in both platform layouts. It tests confirmations, folder creation, copied-key removal, model-source selection, reload, reports and narrow screens. The second intercepts change previews to check the route and options sent by each control without invoking software installers or administrative actions. Use the Ubuntu popup fixture for actual sudo authentication.

With the local Docker engine and the `ubuntu:24.04` image available, run `PYTHONPATH=. python3 tests/workspace_mounts.py` as a regular user. It mounts only a disposable workspace and checks both allowed and refused file operations for each provider group.

## Test cadence

Run the full offline checks locally before each commit. Use `./tests/offline.sh` with PowerShell 7 available as `pwsh` or set `HCM_TEST_PWSH` to its executable. For the current candidate, set `HCM_SKIP_MODEL_TESTS=1` to apply the owner’s llmster and GGUF testing waiver, as routine CI does. Native Windows CI also exercises the helper logic under Windows PowerShell 5.1.

Routine pushes and pull requests run offline CI. Run the heavier Ubuntu checks for the candidate slice revision only. Until the workflow reaches the default branch, include `[qualify slice 1]` in the selected `devel` commit message to run them. Use `[qualify gateway]` for the contained installer and gateway check or `[qualify sudo]` for the policy fixtures. The installer and sandbox checks download Hermes or its Docker image. Use `[qualify slice 4]` for the disposable system gateway removal and popup check on Ubuntu. That job uses a small service fixture.

Build a local candidate with `python3 tools/build-zip.py /tmp/hermes-config-manager.zip`. The archive uses an explicit file list and excludes private inputs.

## Candidate and release

A pull request from `devel` to `main` builds the installable candidate and uploads its SHA-256 with the ZIP. The job uses the short offline suite and checks the extracted launcher. Installations of vendor apps over 100 MB are owner live checks. Run them on the target disposable hosts after implementation.

Before merging a release PR, record owner acceptance against the candidate digest and set the approved release version and licence. The merge workflow compares the resulting ZIP byte for byte with the tested PR artifact and publishes it with the Windows helper only when all release checks pass.

## Owner VM validation

Use the [Strix VM setup, validation and export guide](docs/owner-validation.md) for the v7 owner pass.
