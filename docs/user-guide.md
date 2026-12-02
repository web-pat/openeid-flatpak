# Install and use

Use your ordinary desktop account throughout. This integration is a local
build, not an official release or a Web eID app available from Flathub.
On Debian 13 x86-64, host packages for the user workflow include `flatpak`,
`libflatpak0`, `libglib2.0-0t64`, `python3`, and `make`. For the native Firefox
target install `firefox-esr`; for Chromium use `chromium`. The installer reads bundle metadata
using Python's built-in `ctypes` with `libflatpak.so.0` and `libgio-2.0.so.0`.
No Python GI bindings or host Qt installation is required.

1. Configure Flathub for the chosen installation scope; see the [developer
   guide](developer-guide.md) for user setup and additional build-only tools.
2. Set up PC/SC on the **host**. A fresh Debian 13 installation needed
   these additional packages:

   ```sh
   sudo apt install libpcsclite1 pcscd pcsc-tools
   systemctl status pcscd.service
   ```

   If `pcscd.service` is available but inactive, start it with
   `sudo systemctl start pcscd.service`. The daemon may be socket-activated
   and stop when idle; an active `pcscd.socket` can start it on demand.
   Install the appropriate reader driver if it is missing (`libccid` for
   most USB CCID readers on Debian).

   Verify the reader and card on the host before debugging any Flatpak.
   If available, try `pcsc_scan` locally; stop with Ctrl-C when it detects the
   card. Do not copy its raw output to a public report.
3. Use a native browser package and install the official Web eID extension
   via [RIA's browser setup guidance](https://www.id.ee/en/). A browser
   installed as a Snap or Flatpak is outside the present design, even if its
   product name is the same. Check the browser's About or troubleshooting
   page for its executable path.
4. Build the bundle using the [developer guide](developer-guide.md), or
   obtain a trusted local build. From the checkout, inspect the plan before
   installing. The paths below assume a local build:

   ```sh
   ./scripts/install.sh --user --dry-run --bundle dist/eu.webeid.WebEid.flatpak
   ./scripts/install.sh --user --bundle dist/eu.webeid.WebEid.flatpak
   make doctor
   ```

5. Fully quit and reopen the browser. At a trusted Web eID-enabled service
   check the origin before authenticating. Cancel any unexpected prompt. For
   signing, use only a harmless document whose signature you intend to create.
   Verify the resulting signature independently, for example in DigiDoc4.
   Do not guess PINs: repeated incorrect attempts may block your card.

The installer reuses installed apps, obtains any missing KDE runtime and
DigiDoc4 from the configured `flathub` remote, and installs the trusted
bundle if Web eID is absent. The installer does not explicitly add a
repository, but installing a local bundle is **not remote-neutral**: in an
isolated installation Flatpak automatically configured both the Flathub
runtime remote advertised by the bundle and a bundle-origin remote. Inspect
`flatpak remotes --user --show-details` before and after if this matters.
If Web eID is already
installed, omit `--bundle`. Use `--web-eid-only` to skip DigiDoc4.
`--integration-only` registers host files but
does not install or check either app. To launch DigiDoc4 use the desktop
menu or `flatpak run ee.ria.qdigidoc4`.

## What registration changes

The default user launcher is `~/.local/share/openeid-flatpak/web-eid`;
the private inventory is `~/.local/state/openeid-flatpak/inventory.json`
(both respect XDG paths). The installer places `eu.webeid.json` in each
of these host manifest directories, not inside a browser profile:

- Firefox/ESR: `~/.mozilla/native-messaging-hosts`
- Google Chrome: `~/.config/google-chrome/NativeMessagingHosts`
- Chromium: `~/.config/chromium/NativeMessagingHosts`

Chrome-family defaults honor `CHROME_CONFIG_HOME` then `XDG_CONFIG_HOME`.
For nonstandard browser installations pass `--firefox-dir`, `--chrome-dir`,
`--chromium-dir` or repeatable `--extra-chromium-dir` with absolute **host
manifest directories** to install and doctor. Alternatively pass
`--chrome-user-data-dir` or `--chromium-user-data-dir` for a custom browser
user-data root; the script appends `NativeMessagingHosts`. A different Chromium-family
browser is not thereby tested. Inspect conflicts first: `--replace` opts in
to backing up conflicting regular registrations beside the originals, not
replacing a foreign launcher. Preserve the inventory and backups.

Administrators may inspect `./scripts/install.sh --system --dry-run --bundle dist/eu.webeid.WebEid.flatpak`
for shared paths; system writes require
explicit root action with a checkout and bundle unprivileged users cannot change.
Do not mix user and system registrations or run the
default user workflow with `sudo`.

## Removal and updates

Run `./scripts/uninstall.sh --dry-run`, then `./scripts/uninstall.sh` to
remove unchanged tracked registrations and launcher, restoring any backed-up
registrations. A locally modified file or altered backup requires manual
review. Apps stay installed unless you choose `--remove-apps`, which removes
only apps this workflow first installed whose ref, origin and commit still
match the inventory. Updated or otherwise changed deployments stay installed;
runtimes and app data are retained.
Use `--system` for a system installation. Manage the extension through your
browser separately.

Update the Flathub runtime and DigiDoc4 in their installation scope with
Flatpak. A local Web eID bundle has no guaranteed update feed: review the
new checkout, rebuild or obtain a trusted new bundle, install the updated
bundle explicitly, then rerun the integration installer and doctor. Passing
`--bundle` to the host installer is **not** a forced app upgrade.

## Troubleshooting by layer

| Symptom | First check |
|---|---|
| No reader or card anywhere | Check the physical connection, reader driver, and host PC/SC service (`systemctl status pcscd.service` and, for socket activation, `systemctl status pcscd.socket`). Try one reader/card tool at a time. |
| DigiDoc4 works but site cannot find Web eID | Confirm a native browser, correct user account and profile, enabled official extension, and per-browser native host registration. Fully quit and reopen the browser. |
| Extension reports a missing native host | Run `make doctor`. Check registration points to an existing absolute executable path; a manifest for another browser or another user's home will not work. |
| Host starts but no prompt/card appears | Check Flatpak installation, PC/SC permissions, card insertion and desktop display/session. Do not add host filesystem or all-device access. |
| Sign or authenticate fails after a prompt | Cancel, verify site origin, card validity and correct PIN type. Do not retry a possibly incorrect PIN; check with the issuer. A certificate or relying-party error is not necessarily a transport error. |
| Suspicious or conflicting registration | Stop. Inspect ownership, back up your own configuration and identify other native Web eID installations before changing anything. Do not overwrite or delete their files. |

When reporting a problem provide distribution/version, browser/version and
packaging type, extension and runtime versions, and the failed layer. Redact
personal details; do not attach native-messaging payloads.
