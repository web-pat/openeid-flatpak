# Opt-in Firefox discovery smoke (PikaOS / Debian-family)

This is not part of `make test` or CI. It verifies native-host **discovery**, not authentication, hardware, signing, or any production service.

Prerequisites:

* Native `/usr/bin/firefox` or `/usr/bin/firefox-esr`, Python 3, Flatpak, `dbus-run-session`, and bubblewrap with working unprivileged user namespaces. Do not disable browser sandboxing or change signing/extension policies to make this work.
* The browser must discover the **official signed Web eID extension** in an empty profile without any preference overrides. On the tested PikaOS host, the system's `web-eid-firefox` package provided the XPI in `/usr/share/mozilla/extensions/{ec8030f7-c20a-464f-9b0e-13a3a9e97384}/{e68418bc-f2b0-4459-a9ea-3e72b6751b07}.xpi`. Inspect package provenance with `dpkg-query -S /usr/share/mozilla/extensions/*/'{e68418bc-f2b0-4459-a9ea-3e72b6751b07}.xpi'`. The browser's normal signature checks apply. No unsigned extension, copied user profile, or extension from a user's browser is supported.
* A **disposable** Flatpak user installation under `/tmp` with the built bundle and matching runtime already deployed. Do not point this at your normal Flatpak installation. `FLATPAK_USER_DIR=/tmp/path/to/flatpak flatpak info --user eu.webeid.WebEid` should identify the intended build. No apps, extensions, or dependencies are downloaded by the harness.

```sh
python3 tests/firefox-discovery.py --browser firefox-esr \
  --installation /tmp/opencode/weid-data/flatpak --expect-version 2.10.0+0
# Repeat with --browser firefox for native non-ESR.
```

Each control starts a fresh headless, non-remote browser instance, a loopback-only HTTP fixture, and a private D-Bus session in an isolated namespace. The real home, runtime sockets (including PC/SC), and system Firefox host registrations are hidden; the disposable Flatpak installation is mounted read-only. The fixture asks the signed extension only for `web-eid:status`; it never requests a certificate, PIN, authentication, or signature.

Without a host registration the extension must return `ERR_WEBEID_NATIVE_UNAVAILABLE`. In a **different** temporary home, `scripts/install.sh --user --integration-only` writes the project's unmodified launcher and manifests; the browser must now return `web-eid:status-success`, an extension version, and the expected exact native-app version. Both controls must pass. Lack of a reply is not a successful negative control.
