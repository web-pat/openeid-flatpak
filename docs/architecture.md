# Architecture and security boundaries

```text
Relying-party website
  ↕ Web eID API
Official Web eID extension in the user's native browser
  ↕ browser native messaging (extension allowlist → absolute host executable)
Per-user host launcher
  ↕ flatpak run; native-messaging stdin/stdout
Web eID native app inside the sandbox
  ↕ PC/SC socket
Host pcscd → reader → smart card
```

The [upstream app](https://github.com/web-eid/web-eid-app) handles the
cryptographic request and user interaction. The [extension](https://github.com/web-eid/web-eid-webextension)
is installed through the browser, not injected into a profile by this project.
The host launcher starts the app; it must not parse, log or rewrite native
messages. Native messaging is length-framed binary I/O; even a banner on
stdout breaks the protocol. DigiDoc4 opens documents in its own sandbox and
does not sit in this chain.

## What users need to trust

The Web eID manifest grants only the PC/SC socket, Wayland for the PIN UI,
fallback X11 for desktops without Wayland, and IPC for X11 shared memory.
X11 clients share a less isolated display environment; prefer a trusted
Wayland session. No network, all-device, home or host filesystem grants are
requested. Browser network traffic is outside the native-host sandbox.

- The native browser enforces the manifest's extension allowlist. That is not
  website authentication; only approve requests from the site you intended to
  visit. Check the origin and document before entering a PIN. Cancel unexpected
  prompts. A real signature can have legal consequences.
- The launcher and native-messaging manifests live **outside** Flatpak. A
  process already running as your user could replace them. Use a reviewed
  checkout, use the unprivileged user installation by default, and treat unexpected changes to their
  contents or ownership as a reason to stop.
- PC/SC socket access allows card operations, not just reader discovery.
  The host daemon and reader driver mediate hardware access. Do not solve
  reader errors with blanket USB/device grants, `chmod` on sockets or a
  privileged daemon inside Flatpak.
- Keep the browser, extension, app, runtime and host smart-card stack
  updated. Never share PINs, card numbers, raw requests, tokens, certificate
  dumps or signed documents in bug reports. The sandbox is not a security
  audit and cannot protect against a compromised host or browser.

## PC/SC compatibility and the separate DigiDoc4 sandbox

The PC/SC client inside each sandbox speaks to the host daemon over its
socket, so matching library filenames alone does not establish compatibility.
As a concrete baseline, [Debian 13's pcscd 2.3.3-1](https://packages.debian.org/trixie/pcscd)
uses protocol 4:5 (`src/winscard_msg.h`, tag 2.3.3). The inspected DigiDoc4
Flatpak used pcsc-lite 2.5.4: protocol 4:6 with minimum backward-compatible
client minor 4. In `src/winscard_clnt.c` the client retries with the
server's version when the major matches and the server minor is in range.
The [verification record](verification.md) confirms context establishment
with an isolated 2.3.3 daemon, not that any reader or card has worked.
Recheck both ends when the runtime, app or host changes.

DigiDoc4's separately maintained manifest grants `--device=all`,
`--filesystem=home` and `--share=network`. These are **not** Web eID
requirements. For DigiDoc4, test each proposed reduction separately upstream:
open/save via file portals, reader enumeration and insert/remove events
without raw device access, and which validation services fail offline.
Do not silently remove grants users depend on or copy these grants into
the native host.

## Separate milestone: sandboxed browsers

Snap and Flatpak browsers may not see host registration files or be able to
execute the registered launcher. The native-browser design does **not** imply
support for those browsers. A later milestone must identify a supported,
versioned native-messaging portal or distribution-provided bridge, verify
extension identity and user consent across the boundary, test restart,
update and removal, and rerun the card matrix separately for each browser
package. Do not grant the browser host command execution or broad filesystem
access as a workaround.

One candidate is [xdg-native-messaging-proxy](https://github.com/flatpak/xdg-native-messaging-proxy#readme),
packaged for example in [Debian trixie-backports](https://packages.debian.org/trixie-backports/xdg-native-messaging-proxy).
This host service differs from the older Ubuntu portal implementation.
Access to `org.freedesktop.NativeMessagingProxy` is a **browser-side**
permission and can expose other host applications, not just Web eID.
This project neither installs it nor recommends permission overrides.
For a future Firefox milestone inspect the actual browser build and the
`widget.use-xdg-desktop-portal.native-messaging-proxy` preference (default
0 in the upstream main revision inspected). The proxy's Chromium mode is
not proof a Chromium build uses it: [Flathub Chromium](https://github.com/flathub/org.chromium.Chromium)
documents its own extension point. Confirm which mechanism is shipped and
its security properties before testing with any card.
