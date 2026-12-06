# Developer guide

## Packaging decisions

Reuse [DigiDoc4 from Flathub](https://flathub.org/apps/ee.ria.qdigidoc4)
rather than vendoring another [DigiDoc4 build](https://github.com/open-eid/DigiDoc4-Client).
At research time the published package was 4.11.2 on KDE 6.11. These are
observations, not required pins for an independently updated app. No reusable
Web eID native-host Flatpak was identified; package the upstream native app,
not the browser, extension, card daemon or a second DigiDoc4.

## Local x86-64 build

Use an ordinary Linux user account with `make`, Git, Python 3 (with
PyYAML for tests), Flatpak, `flatpak-builder` and `elfutils`. On Debian
and Ubuntu, install `elfutils` on the host (`sudo apt install elfutils`):
`flatpak-builder` uses `eu-strip` and `eu-elfcompress` during
post-processing. If either command is reported missing after compilation,
check that it is installed and on the host's `PATH`, then rerun `make build`.

You do not need a RIA Ubuntu package repository or host Qt6 development
packages. The native app is Web eID **2.10.0** (`eu.webeid.WebEid`); the
compiler, Qt and build headers come from the SDK and the manifest's source
modules.

The Web eID release archive includes its libelectronic-id submodule sources.
`modules/pcsc-lite.yml` builds the 2.5.4 client libraries only; the host
daemon is not bundled. GoogleTest is a build-time dependency removed during
cleanup. The build does not install either app or register anything in a
browser. It writes the `stable` branch to `repo/` and the bundle plus its
SHA-256 file to `dist/`.

```sh
flatpak remote-add --user --if-not-exists flathub https://flathub.org/repo/flathub.flatpakrepo
flatpak install --user flathub org.kde.Platform//6.11 org.kde.Sdk//6.11
make test
make build
(cd dist && sha256sum --check ./*.sha256)
```

`manifests/eu.webeid.WebEid.yml` specifies the runtime, sources and runtime
permissions. CI builds the bundle, verifies its checksum and exercises the
installed runtime without a card. See [the workflow](../.github/workflows/)
for exact commands; check its actual run result before treating it as
evidence. A checksum detects accidental changes but does not authenticate
who built the bundle.

## Host path safety

In non-root user scope, accepting a user-owned plain `0775` directory with a
warning is a compatibility decision, not a trust decision. A matching name,
numeric UID/GID, or apparently empty membership does not establish that the
group is private. On an allowlisted filesystem, distinguish a confirmed
absence of an extended ACL from the separate mask-only case, which still
requires positive ACL evidence. See the [security boundary](architecture.md#host-path-trust).
Keep existing directory modes, ownership and ACLs unchanged; handling
new directories safely under the caller's `umask` is a separate concern.

Use `make test` for regression checks. Then follow the [pending path
permission checks](manual-tests.md#pending-path-permission-validation):
first use a disposable staging tree to exercise real script entry points
without writing to a live browser configuration; separately run the full
install, doctor, browser discovery and uninstall with a real desktop account
and native browser on a disposable host or VM. `--dry-run`, a successful
staged registration, and a passing doctor are not substitutes for browser
discovery. Report them separately and leave any unrun checks pending.

## Updating

1. Review upstream release notes, licences, source provenance and supported
   SDK/runtime branches. Verify release tag → immutable commit and submodule
   pins or verify archive digests. Do not build from moving branches or use
   unchecked downloads. Review patches against the new source.
2. Compare native-host identity, allowed extension IDs, native protocol,
   installed executable, runtime libraries, GUI backends and PC/SC support
   against upstream. Reassess permissions individually; do not broaden them
   silently to fix regressions.
3. Build from a clean directory, test the user install, and exercise an
   upgrade without replacing unrelated user files. Record commit, toolchain,
   runtime and extension versions with results. Run the [manual
   matrix](manual-tests.md), including removal. If a hardware or browser
   check cannot run, leave it pending.

## Flathub submission is not a release step here

[Flathub's generative AI policy](https://docs.flathub.org/docs/for-app-authors/requirements#generative-ai-policy)
prohibits AI-assisted manifests and submission interactions. **Do not submit
this generated manifest or use AI assistance to interact with a submission.**
Cosmetic edits or copying it into another repository are not a path around
the policy.

An interested human/upstream team would need to make an independent
packaging effort, consult the then-current [submission
requirements](https://docs.flathub.org/docs/for-app-authors/submission/),
coordinate app ID and branding with upstream, and handle review themselves.
They should first establish whether the external per-user host registration
is eligible at all. Review least privilege, source availability, metadata,
licences, update ownership and real-device validation before distribution.
Nothing here asserts acceptance, submission, verification or endorsement by
Flathub, RIA or upstream.
