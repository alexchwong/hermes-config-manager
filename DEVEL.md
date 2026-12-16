# Development

Use Python 3.12 or later on supported Ubuntu. Run `python3 -m unittest discover -s tests -v` and `node --check hcm/app.js`. The offline suite binds a loopback server and uses disposable directories.

With Docker available, `./tests/run-ubuntu-popup.sh` launches the production GUI under Xvfb as a disposable non-root user. The fixture uses an ephemeral password and enters it into the actual xterm sudo prompt. The container is removed on exit. The test qualifies only the classic sudo default and Docker package installation. It does not qualify Docker runtime, sudo-rs, Windows or a live host.

See the CI jobs for the official Hermes installer preflight and runtime test results. The full slice 1 automated gate remains outstanding.
