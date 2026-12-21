# Project guidance

This is an unofficial Web eID native-host Flatpak and host integration for
native Linux browsers. Read [README.md](README.md) and the
[developer guide](docs/developer-guide.md) before changing behavior.

## Architecture and boundaries

- The browser's official extension uses native messaging through the
  host-side launcher and allowlisted manifests in `integration/`; the launcher
  runs the sandboxed app. Preserve framed stdin/stdout: never log, print
  banners, parse or rewrite messages there. Sandboxed browsers are a separate,
  unsupported milestone, not a reason to grant broad host access.
- `manifests/eu.webeid.WebEid.yml` packages the app; `modules/` supplies
  PC/SC client libraries and build-only GoogleTest. Host `pcscd` and reader
  drivers remain outside the sandbox. PC/SC socket access permits card
  operations, not just discovery; do not add blanket device, filesystem or
  network grants to fix a problem. DigiDoc4 is a separately maintained app.
- `scripts/host.py`, called by the install, uninstall and doctor wrappers,
  manages host integration and its inventory. Preserve unrelated registrations,
  backups and existing directory permissions, ownership and ACLs. Full path
  chains and mount assumptions matter. In non-root user mode, a qualifying
  user-owned plain `0775` directory may be accepted with a warning: group
  writers can replace integration files; this is not proof of a private group.
  Follow the detailed [host path trust rules](docs/architecture.md#host-path-trust).

## Build and verification

- `make test` runs Python unittest discovery; tests require Python 3 and
  PyYAML. `make build` uses Flatpak, flatpak-builder, host elfutils and the
  KDE 6.11 runtime/SDK; it force-cleans `build-dir/` and writes `repo/` and
  `dist/`, without installing the app or browser integration. Verify with
  `(cd dist && sha256sum --check ./*.sha256)`; a checksum is not provenance.
- CI also validates the manifest and shell syntax, installs the built bundle
  and runs `WEBEID_REAL_RUNTIME=1 dbus-run-session -- make test`. Consult
  [the workflow](.github/workflows/build.yml) for prerequisites and exact
  checks; do not claim a CI pass without inspecting its result.
- Builds use mocked cards and exclude upstream integration tests. Never prompt
  for real credentials during automated builds or tests. Use disposable
  staging paths for host-script tests, not live browser configuration; real
  install, discovery and removal require a disposable host or VM. The opt-in
  [Firefox discovery harness](tests/firefox-discovery.md) needs a disposable
  Flatpak installation and does not test authentication or signing. Record
  staged, browser and hardware results separately, leaving unrun checks pending
  in the [manual matrix](docs/manual-tests.md).

## Updates

Follow [UPDATE.md](UPDATE.md) and the [developer update guide](docs/developer-guide.md#updating).
Pin source archives and hashes together; use the upstream Web eID release
asset containing submodules, not GitHub's generated source archive. Verify
provenance and digests, review module pins, licenses, runtime support and
upstream native-host identity, allowlists and protocol. If changing the
runtime branch, also update `RUNTIME` in `scripts/host.py`. Retest upgrades,
host registration and the manual card matrix; do not silently broaden
permissions. CI's scheduled source checker detects updates, not releases;
artifacts are not a published update channel. Publication requires explicit
authorization, and the developer guide's Flathub policy warning applies.
