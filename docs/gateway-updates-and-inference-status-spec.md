# Gateway startup, update offers and local inference status

**Status:** First pass, second phase and confirmed upgrade follow-up implemented · **Date:** 2026-12-18 · **Target:** HCM on native Ubuntu

## Upgrade follow-up

- Native Linux Desktop and Gateway share Hermes Agent's source release result. This does not verify a compiled Desktop build or a running Gateway. For a verified launcher and source installation, confirmation runs `hermes update` in a supported terminal (including Ptyxis), using the configured channel. The stable release shown in HCM is for comparison only. Local checkout changes trigger a warning; unsupported layouts retain vendor guidance.
- A newer LM Studio release can be installed alongside existing AppImages. HCM checks destination eligibility separately from release availability. Confirmation binds the architecture-specific URL and the publisher's SHA-512. The download is verified before publication without overwriting any existing file. Individual owner-controlled AppImages can be moved to Trash after HCM verifies LM Studio is stopped and rechecks the selected file's identity. Both operations accept group-writable paths only for an identifiable private user group without an extended writable access ACL. Neither changes directory permissions.
- A newer llmster release can be reviewed for an HCM-managed native layout. Confirmation binds the installer version and SHA-256; changed bytes or local state invalidate the plan before pausing services. A private backup protects the prior runtime and CLI on installer or version-verification failure. If runtime restoration fails, don't restart services against the partially recovered runtime. Old-runtime cleanup and downgrade remain deferred. Independently managed installations use the vendor instructions.
- Docker Engine reports the local server version and API 1.44 compatibility baseline, separately from connection availability. No Engine release check or upgrade action; sandbox image refresh is independent.

## Second phase — explicit checks and llmster configuration

These narrow exceptions supersede the first-pass deferrals below. Inventory remains offline; Windows helper behavior and existing apply permissions are unchanged.

- **V1–V3:** Installed component details offer an informational version check. LM Studio uses the architecture-specific download redirect without following it. llmster reads the official installer’s version declaration as text only. Hermes compares its local stamp (or legacy literal version) with the latest stable GitHub release. No installer is executed and no Update action is enabled.
- **M1–M4:** Opening or refreshing native llmster Configure lists language models only when the current user's recognized llmster executable owns the single loopback listener before and after the request. Manual entry remains available. Show model maximum, loaded context, matching default-profile caps, saved settings and GPU observations separately. KV-cache placement never establishes layer offload. Ambiguous instances leave runtime settings unknown. Recheck the model maximum at preview and before saving; retain the existing 262,144-token ceiling and off/max choices. No model load, generation or service change during detection.

The decisions below describe the intended behavior. See **Implemented in the first pass** for what is in the code. Include a change only if its risk is low **and** its utility is at least moderate. A short patch is not necessarily low risk: selecting the wrong gateway profile, running an unverified executable or stopping another service can affect a working installation.

## Decisions

| ID | Deliverable | Risk | Utility |
| --- | --- | --- | --- |
| G1 | Start an already installed, verified default user gateway despite unrelated profiles | Low within the restrictions below | High |
| U1 | Remove routine reinstall offers and suppress unverified updates | Low | High |
| U2 | Display installed versions from existing local evidence and compare Ubuntu package candidates | Low | High |
| L1 | List individual LM Studio installations and identify the running version when possible | Low | High |
| L2 | Show desktop, llmster, service and watchdog state independently | Low | High |

No new privileged actions, vendor downloads, background polling, service migrations or process-control commands. Do not change Windows helper behaviour. Shared UI changes must not imply that unsupported Windows version or runtime checks succeeded.

## G1 — Existing default gateway

**Problem.** The default configuration check rejects any nonempty profiles directory. It runs both during operation preview and immediately before startup. A sibling profile such as `cloud` does not itself establish that the installed default unit needs migration.

**Change boundary.** In `hcm/services.py`, keep the restrictive default for `gateway_config`. Allow sibling profiles only on the existing `gateway-start` path after positively establishing the following conditions, both at preview and immediately before execution:

1. The standard user unit `hermes-gateway.service` is loaded from the expected regular, user-owned, non-symlink file. Keep the existing startup and activity preconditions. Reject overrides, unresolved manager state, pending unit reloads and ambiguous competing gateway targets.
2. The effective command uses a recognised owner-controlled Hermes executable, the standard `gateway run` arguments and an explicit default `HERMES_HOME` equal to the user's `.hermes` directory. Reject named-profile arguments, conflicting environment sources and unrecognised layouts. A filename alone is insufficient.
3. Require an explicit `HERMES_SUPERVISED_CHILD=1` so the service does not follow the interactive profile selection. Start the verified existing unit directly with `systemctl --user start hermes-gateway.service`, bypassing Hermes CLI target selection and unit refresh. Keep the existing startup invocation when there are no sibling profiles. If verification fails, explain the reason and leave the unit untouched.
4. Bind the verified unit identity, content digest and default configuration digests to the confirmed plan. Recheck before the first startup side effect. Abort on mismatch; never silently regenerate a different plan. Use the same eligibility rule for preview and execution.

Keep the existing configuration, listener, backup, enablement and rollback checks. State in the confirmation that successful startup also enables login startup. Do not read named-profile secrets, change profiles, rewrite units or alter install, repair, migration or stop policy. Never suggest deleting a profile to bypass a failed check.

**Acceptance:** A recognised disabled, inactive default unit with a sibling `cloud` profile passes both checks and retains the existing start, verify and enable sequence. A changed unit, drop-in, wrong home, ambiguous launcher target or changed configuration prevents startup. Listener verification failure still invokes recovery. Existing no-profile startup continues to work.

## U1 — Action eligibility

Apply one decision rule to application cards, detail views, menus, setup shortcuts and confirmation entry points in `hcm/app.js`. Do not remove recovery backends or change uninstall semantics. Audit duplicate labels that dispatch the same operation, notably llmster and bundled tooling.

| Evidence | Normal UI |
| --- | --- |
| Confirmed absent | Offer Install where supported |
| Presence uncertain | Explain the uncertainty; offer rescan, not installation over an unknown target |
| Installed, strictly newer actionable candidate | Show `installed → candidate` and one Update action |
| Installed, equal candidate | Show both versions and `No newer version in local lists` for APT |
| Installed, older candidate | Show both versions; no downgrade or update offer |
| Installed, candidate unverified or comparison failed | Show known version and `Not checked`, `Unavailable` or `Unknown` as appropriate; no Update |

Never offer routine **Reinstall**, including same-version replacement under another label. Preserve independent actions such as Uninstall and diagnostics where already supported. Do not describe a rescan as a vendor update check. Vendor documentation may remain accessible as documentation, not a promised upgrade.

Gateway code is supplied by Hermes Agent. Link to its details instead of advertising an independent gateway update. Distinguish the Linux desktop build from its source checkout. Keep sandbox image refresh separate from Docker Engine upgrades; it is not proof of an available Engine update. Do not replace a suppressed action with a new installer or repair path.

## U2 — Version evidence and APT candidates

Extend `hcm/inventory.py` without replacing existing `paths`, `status` or `version` fields. Use optional `candidateVersion`, `versionSource` and `updateState` fields. States: `not_checked`, `unknown`, `equal`, `older`, `newer`. Missing fields must never enable Update. Compute comparisons on the backend, not with JavaScript string ordering.

- Reuse the installed versions returned by `dpkg-query` for `libatomic1`, `build-essential` and `openssh-server`. Read local `apt-cache policy` output for these fixed package names with a bounded timeout and stable locale. Keep package and architecture identity consistent. No repository refresh, network request or elevation during inventory.
- Compare the full versions with `dpkg --compare-versions`, preserving epochs and Ubuntu revisions. Treat missing candidates, `(none)`, malformed output, inconsistent installed versions and tool errors as unknown. Label candidates as coming from local package lists, which may be stale.
- Only expose Update where the existing package operation can target the candidate shown. Include package, installed version and proposed version in the preview. Recheck before applying; on drift require a fresh preview. If the existing action cannot enforce the confirmed target, keep the comparison informational and defer execution support. Do not broaden privileged command permissions.
- Use passive local evidence for LM Studio and llmster as described below. For Hermes and other apps show a version only when already available from trustworthy evidence. Do not run the Hermes updater, `hermes --version`, `lms`, an AppImage or another discovered executable as part of inventory. A before/after report is not a proposed version.

**Acceptance:** Test equal, newer, older, missing and malformed candidates, Debian epochs, changed candidates after preview and unavailable tools. Test every affected entry point, including menus and setup pages. An installed app without a verified target offers neither Update nor Reinstall. An absent app retains its supported Install action.

## L1 and L2 — Read-only local inference inventory

**Problem.** Discovery already lists AppImages and separates HCM user services from a pre-existing system service. The application panels do not make the running application, version and service arrangement clear. The system unit named `lmstudio.service` is not evidence that the desktop is running.

### Evidence and presentation

1. Keep existing discovery locations. Add an `installations` list with path and nullable version for each distinct installation. Parse only recognised AppImage filenames and versioned llmster runtime directories. Preserve build suffixes. Deduplicate aliases to the same file, not different installations with the same version. Display unrecognised filenames without guessing a version. Do not treat the shared `lms` CLI as proof of llmster installation.
2. Display all installed desktop versions with their paths. A fixture containing `LM-Studio-0.4.21-2-x64.AppImage` and `LM-Studio-0.4.30-2-x64.AppImage` must show both. Label a version `Newest installed` only when local ordering is unambiguous. Never infer vendor availability from this ordering. No launch selector until launching is supported.
3. Use read-only, current-user Linux process evidence. Match llmster against the recognised runtime executable. For desktop, require corroborating executable or AppImage identity, not a command-line substring. Group Electron helpers under their application. Exclude the llmster tree. Do not return raw command lines, environment variables or unrelated process details to the UI or logs.
4. Report application `runtime` independently for each app, with nullable `runningVersion`. Map an observed process to a version only with positive evidence. Show `Running — version unknown` when identity is clear but the release is not. Use `Unknown` for insufficient visibility and `Stopped` only after a conclusive negative check. Handle processes exiting during a scan without failing inventory.
5. Reuse `unit_details` to show the system pair `lmstudio.service` and `lms-watchdog.timer` separately from the HCM user pair `hermes-config-manager-llmster.service` and `hermes-config-manager-llmster-watchdog.timer`. Retain scope and raw service/timer state. Distinguish missing units from an unreachable manager. Do not attribute a service to a runtime solely by name, active state or port number.
6. If both runtimes are detected, or the watchdog is active without its service, flag the observed mismatch without attempting recovery. Do not claim API readiness from process state. No new API probe, model query or automatic refresh loop. Refresh through the existing inventory rescan.

**Acceptance:** Cover desktop only, llmster only, both, neither, shared CLI only, inaccessible process data, ambiguous AppImage version, active service without a confirmed process, active timer with inactive service and both systemd scopes. An unrelated port listener must not identify either runtime. Inventory must never launch, signal or stop an application.

## Deferred decisions

The example scripts `llmster-ctl` and `lmstudio-stop` describe an existing deployment, not dependencies. The latter also shuts down llmster and may signal unrelated port owners. Never invoke it as a desktop-only action.

| Deferred work | Risk | Utility | Reason |
| --- | --- | --- | --- |
| Unverified gateway exception, named gateway orchestration or migration | High | High | Could start the wrong profile or alter existing units |
| Separate gateway startup from login enablement | Moderate | Moderate | Changes persistence and recovery semantics |
| Start, stop or restart the existing system llmster service and watchdog | Moderate | High | Requires privileged unit validation and partial-failure recovery |
| Launch a chosen desktop AppImage, block conflicting launches or switch runtimes | Moderate | High | Discovery is not executable trust; switching can interrupt inference |
| Desktop graceful stop or force stop | Moderate to high | High | Process ownership and stale identity must be resolved before signalling |
| New API health probes and model enumeration | Moderate | Moderate | Endpoint ownership is uncertain; CLI probes may start applications |
| Vendor release checks, Docker digest checks, new privileged update paths and Windows parity | Moderate to high | High | Requires source-specific target verification and integration testing |
| Remember launch selection, redesign navigation, add a standalone repair menu | Low | Low | Little benefit without the deferred controls or a proven repair need |

## Verification for a future implementation

Follow `DEVEL.md`. Add disposable Python fixtures for gateway preview/execution, local package metadata, process discovery and unit state. Extend browser checks for action visibility, version labels and narrow layouts. Mock all service and installer commands; never use the operator's live gateway, package database for writes, watchdog or inference processes as test targets.

Run `python3 -m unittest discover -s tests -v`, `node --check hcm/app.js`, `PYTHONPATH=. python3 tests/browser_ui.py` and `PYTHONPATH=. python3 tests/browser_actions.py` from the repository root, then the documented offline suite before committing implementation changes.

## Implemented in the first pass

| ID | Implemented | Still deferred |
| --- | --- | --- |
| G1 | The first pass added a diagnostic; the gateway follow-up now starts the verified default user `hermes-gateway.service` directly when sibling profiles exist. Preview and pre-start checks bind the effective target, unit and executable evidence, and default configuration to the confirmed plan. Existing no-profile startup, listener verification, login enablement and recovery are unchanged. | Startup of unrecognized unit layouts and named gateway orchestration. |
| U1 | Normal component actions no longer offer routine reinstall or unverified update. Install is gated on absence; uncertain presence leads to rescan or the existing Windows helper check. Shared tooling is not offered as an install over an existing sibling asset. Uninstall and recovery backends remain. Gateway links to Hermes Agent; sandbox image refresh is labeled separately from Docker Engine upgrades. | No new vendor checks or replacement workflows. |
| U2 | Native Ubuntu inventory compares `libatomic1`, `build-essential` and `openssh-server` against architecture-qualified local APT evidence using `dpkg`. Candidates and comparisons appear on existing native Ubuntu package panels; OpenSSH is kept in the inventory without a new native management screen. Rescan does not refresh package lists. | Executable APT updates: the current package operation does not pin the confirmed candidate. Candidate drift at apply is not applicable until there is a version-pinned action. |
| L1 | Native Ubuntu shows distinct LM Studio and llmster installations and their paths, with recognized local versions and build suffixes. A newest-installed label is shown for LM Studio only when local ordering is clear. | Launch selection and vendor release comparisons. |
| L2 | Native rescans report current-user desktop and llmster process observations, running versions only when supported by the evidence, and the system and HCM user service/watchdog pairs independently. Panels flag both runtimes running and an active watchdog with an inactive, failed or missing service. There is no API readiness claim, polling, or automatic recovery. Windows helper behavior is unchanged. | Live confirmation against additional vendor installation layouts; unknown or inaccessible evidence remains unknown. No new process or service controls. |

**Validation:** Python unit tests, JavaScript syntax checking, and both Chromium browser suites passed, including the two platform layouts and narrow-screen status rendering. The offline suite passed its Python, JavaScript and shell checks but could not run its Windows checks because `pwsh` was unavailable. Gateway and process behavior were tested with disposable fixtures, not by starting or stopping the operator's services or applications.

**G1 follow-up validation:** Disposable fixtures cover sibling-profile startup, preview drift, and listener-failure recovery. The installed unit passed the read-only preview; live startup was not attempted.
