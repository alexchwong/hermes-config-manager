# Development

Cloud Hermes must not have access to Local Safe. Library publication remains one-way, from Cloud Library to an independent read-only copy for Local Hermes. HCM must preserve the owner's Docker access without granting Docker access to either managed agent.

HCM must not install, start, restart or repair independent Hermes gateways. Preserve existing installations unless the owner reviews and approves a supported stop or removal. Keep refusal tests, not executable implementations or success tests for retired operations.

Every user-facing error must either provide an actionable resolution, direct the user to the relevant HCM functionality, or explain why automatic resolution is unsafe and identify the appropriate recovery procedure.

Use Python 3.12 or later on supported Ubuntu. See the [test guide](tests/README.md) for automatic CI, manual diagnostics and local checks.

Build a local candidate with `python3 tools/build-zip.py /tmp/hermes-config-manager.zip`. The archive uses an explicit file list and excludes private inputs.

## Candidate and release

Linux Hermes Desktop discovery, CI staging and installation must use the official Nous Research stable feed without GitHub API requests or credentials. Validate the vendor origin, version, architecture, filename, size and SHA-512. Recheck the reviewed release before installation. Enforce these rules with offline tests.

A pull request from `devel` to `main` builds the installable candidate and uploads its SHA-256 with the ZIP. The job uses the short offline suite and checks the extracted launcher. Use disposable infrastructure for vendor installation tests. Record unavailable vendor paths separately from the fixtures that exercise their security properties.

Before merging a release PR, record owner acceptance against the candidate digest and set the approved release version and licence. The merge workflow compares the resulting ZIP byte for byte with the tested PR artifact and publishes it with the Windows helper only when all release checks pass.


See the [isolation matrix](docs/owner-validation.md#isolated-cloud-and-local-hermes-v3) for owner validation.

## Managed evidence and changes

The default and preserved pages use the same protected review path. Dispatch binds the installation fingerprint, role and profile identities. The service rechecks the policy digest, quiesces both roles, snapshots and journals the selected write, then verifies the allowed file delta. Private snapshot summaries use the archived policy hash. Portable restore and removal start with empty lists.

Status inspects protected profile bindings, Imports and copy generations through directory descriptors. Copy freshness is separate from directory evidence. Only a byte match against the compiled current hint exposes its value. The report projects fixed descriptions and bounded fields from the existing private operation records and a separate current status read. No activity database or automatic retry is needed.

Provider startup is independent of assignment. The protected service handles system units, the owner handles user units and the paired helper confirms ordinary Windows sign-in changes. No vendor job runs in a normal phase gate. See [test selection](tests/README.md) and [owner validation](docs/owner-validation.md).
