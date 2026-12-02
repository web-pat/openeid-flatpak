# Verification record: local x86-64 build

The build worker built the Web eID bundle and installed it in an isolated
Flatpak user installation. This records one local build, **not** a published
release or a reproducibility, security or real-card certification.

| Artifact | Recorded value |
|---|---|
| Bundle | `dist/eu.webeid.WebEid.flatpak` (1,009,312 bytes) |
| Bundle SHA-256 | `8924d2cd491f1cd2f023a74c6bcdb4a0e78e0af534ef390bdd220a8ce35fef09` |
| OSTree ref in `repo/` | `app/eu.webeid.WebEid/x86_64/stable` |
| OSTree commit | `fecbce5034fec81df416b04097735f0265368c3548ed731aec5a72bb0c8d7f05` |

**Inputs:** Web eID 2.10.0 (upstream commit
`9fbc92585d7597be50c7625c9e2dfd2b651dbdbe`), libelectronic-id
`c9ee15991332d6668b2d284f9c0802aa80b7f1b2` including libpcsc-cpp,
pcsc-lite 2.5.4 and build-only GoogleTest 1.17.0. KDE SDK/Platform 6.11,
Qt 6.11.3, OpenSSL 3.5.9, GCC 15.2.0; Flatpak 1.18.4 and flatpak-builder
1.4.12.

| Check | Result and limit |
|---|---|
| Upstream CTest | `libelectronic-id-test-mock`, `libpcsc-cpp-test-mock`, `libpcsc-mock-test` and `web-eid-tests` passed. No reader/card integration tests claimed. |
| Automated suite | 18/18 passed: four real packaged-app checks and 14 fixture/static checks. Used `FLATPAK_USER_DIR` selecting the isolated installation and `WEBEID_REAL_RUNTIME=1 dbus-run-session -- make test`. These checks are **not** the manual acceptance steps. |
| Separate installer verification | Fault injection exercised recovery at eight install and 14 removal interruption points. Bundle preflight refused incorrect app ID, branch and architecture. These checks are separate from the 18-test total. Deployment-origin and file-mode regression checks also passed. |
| Separate desktop client | DigiDoc4 `ee.ria.qdigidoc4` 4.11.2 (`x86_64/stable`) was installed from Flathub alongside Web eID in the isolated scope. Signing and encryption were not tested. |
| AppStream metadata | `appstreamcli validate --no-net` passed. This is not a Flathub eligibility check. |
| Host daemon | Client established PC/SC context against PikaOS pcscd 2.5.2; reader enumeration returned `SCARD_E_NO_READERS_AVAILABLE`. No reader/card was demonstrated. |
| Older daemon | Against an isolated upstream pcscd 2.3.3, protocol negotiation fell back from 4:6 to 4:5 and context establishment succeeded. This is not a Debian 13 hardware test. |

During local bundle installation Flatpak automatically configured the
bundle-advertised Flathub runtime remote and a bundle-origin remote. The
installer did not explicitly add either.

## Browser discovery

This is a historical PikaOS 4 smoke test, outside the current acceptance
matrix. Native Firefox 158.0.1 and Firefox ESR 153.5.0 both returned
`web-eid:status-success` using the official distribution's packaged Web eID
extension 2.2.1 and native host 2.10.0+0. The test used fresh headless
profiles, loopback-only networking and a private bus, with system registration
and the PC/SC socket hidden. As a negative control, ESR without the project's
registration returned `ERR_WEBEID_NATIVE_UNAVAILABLE`.

This verifies **discovery only**, not a card operation. Native Chrome and
Chromium were unavailable. The test did not cover reader/card recognition,
PIN dialogs, authentication, signatures, encryption or decryption.
See the [manual acceptance matrix](manual-tests.md) for the separate
Debian 13 Firefox ESR results.
