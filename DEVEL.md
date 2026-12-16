# Development

Use Python 3.12 or later on supported Ubuntu. Run `python3 -m unittest discover -s tests -v` and `node --check hcm/app.js`. The offline suite binds a loopback server and uses disposable directories.

With Docker available, `./tests/run-ubuntu-popup.sh` launches the production GUI under Xvfb as a disposable non-root user. The fixture uses an ephemeral password and enters it into the actual xterm sudo prompt. The container is removed on exit. The test qualifies only the classic sudo default and Docker package installation. It does not qualify Docker runtime, sudo-rs, Windows or a live host.

## Test cadence

Run the full offline checks locally before each commit. Use `./tests/offline.sh` with PowerShell 7 available as `pwsh` or set `HCM_TEST_PWSH` to its executable. Native Windows CI also exercises the helper logic under Windows PowerShell 5.1.

Routine pushes and pull requests run offline CI. Run the heavier Ubuntu checks for the candidate slice revision only. Until the workflow reaches the default branch, include `[qualify slice 1]` in the selected `devel` commit message to run them. Use `[qualify gateway]` for a targeted retry of the contained installer and gateway check. The expensive checks download Hermes or the sandbox image.

Build a local candidate with `python3 tools/build-zip.py /tmp/hermes-config-manager.zip`. The archive uses an explicit file list and excludes private inputs.
