# Hermes Config Manager

A local browser interface for managing Hermes on Ubuntu and WSL2. The current checkout contains the first part of foundation v7 slice 1.

## Run

On Ubuntu 24.04 or later, open a graphical session and run `./hermes-config-manager` as your regular user. For WSL2 use Ubuntu with WSLg and open the printed loopback URL in your browser. The URL contains a private session token.

The GUI can preview and create an agent workspace, inspect basic component state, and preview installation of Ubuntu's `docker.io` package. Docker package installation requires an xterm popup and the supported Ubuntu classic sudo default. Enter your password only at the sudo prompt. Other policies are refused. The package action does not add group membership or qualify the Docker engine.

The Hermes Agent action checks the official script hash, runs it without sudo access and checks the installed version and doctor result. User gateway management, WSL configuration and subsequent slices require further implementation and qualification.
