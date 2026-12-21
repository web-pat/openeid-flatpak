# Open-EID Flatpak integration for Linux

This unofficial project connects a **native Linux browser** to the Web eID
native host packaged in a Flatpak. DigiDoc4 is a separate desktop app; installing
it does not register a browser native host. Neither app replaces the host's
smart-card service or the browser's Web eID extension.

Start with the [user guide](docs/user-guide.md). For packaging and maintenance,
see the [developer guide](docs/developer-guide.md), [architecture and security
boundaries](docs/architecture.md), and [manual validation matrix](docs/manual-tests.md).

Most manual checks passed on Debian 13 with native Firefox ESR, but the
full end-to-end checklist has not passed. The [manual validation matrix](docs/manual-tests.md)
records which checks are still pending. PikaOS and Ubuntu are outside this
project's test scope. Use RIA's official ID software installer on
[Ubuntu releases supported by RIA](https://www.id.ee/en/id-software/id-software-computers/supported-operating-systems).
The [verification record](docs/verification.md) retains
the historical PikaOS 4 Firefox results for browser discovery only.

In non-root user scope, the installer can accept user-owned plain `0775`
paths such as `~/.local` and `~/.mozilla` with a security warning. These
directories remain group-writable. The installer cannot protect browser
integration against modification by group writers. See
[path permission troubleshooting](docs/user-guide.md#path-permission-errors).
Do not use `sudo` to retry a user installation.

### Host smart-card setup on Debian 13 trixie
See this [blogpost](https://www.patrickweber.info/en/estonian-id-card-open-eid-flatpak-linux/) for **user installation instructions**.

A fresh Debian 13 installation needed additional host PC/SC setup. Install
the packages on the host and check whether the daemon is running:

```sh
sudo apt install libpcsclite1 pcscd pcsc-tools
systemctl status pcscd.service
```

If `pcscd.service` is available but inactive, start it with
`sudo systemctl start pcscd.service`. See the [user guide](docs/user-guide.md)
for reader drivers and testing the reader on the host.

The project's packaging is [Apache-2.0 licensed](LICENSE); that licence does not
relicense bundled or separately installed components.

## Pre-release checklist

- [x] Build verification tests passed
- [ ] Complete Flatpak installation validation across the remaining in-scope configurations
- [x] Open eID authentication, signing operational

### Public Flatpak distribution TODO

Decision (2026-12-03): publish Web eID through a signed Flatpak OSTree
repository on GitHub Pages, rather than submit the app to Flathub.
This is the plan, not a live update channel; all work below is pending.

- [ ] Protect release tags and restrict the publishing workflow to approved
  tags. Reuse the existing build and app ref `app/eu.webeid.WebEid/x86_64/stable`.
- [ ] Serve the repository at a stable HTTPS URL
  (`https://web-pat.github.io/openeid-flatpak/repo/`). GPG-sign both OSTree
  commits and the repository summary. Keep the private key in a protected
  release-environment secret unavailable to pull-request jobs. Publish the
  public key fingerprint and document secure backup, recovery, and rotation.
- [ ] Publish a `.flatpakref` or `.flatpakrepo` with the repository URL and
  public key, and document Flathub as the source for the required runtime.
- [ ] Document and test how to switch an existing local-bundle installation
  to the signed remote in the same scope (`--user` or `--system`), without
  losing app data or browser native-host registration. Verify that subsequent
  updates come from the new remote.
- [ ] Keep host browser registration and host PC/SC setup and maintenance
  separate from Flatpak install and update; document when host-side action is
  needed.
- [ ] Test a clean install from the signed remote and a `flatpak update` from
  one signed release to a second. Smoke-test native browser integration after
  both installation and update.
- [ ] Define a bounded release history and test rollback to a retained signed
  release. Measure the published site size and estimate monthly bandwidth
  from measured install and update downloads before launch; monitor both
  after launch against the [GitHub Pages limits](https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits):
  a 1 GB maximum published site size and a 100 GB/month soft bandwidth limit.


### When to update this Flatpak
This repository packages the native host that Firefox or Chromium launches. *DigiDoc4* comes from Flathub as a flatpak installed alongside. The Web eID extension updates through the browser, and the host PC/SC service and reader drivers update through the distro. Those components can change independently.

# Disclaimer of Warranty and Limitation of Liability

## Unofficial community project

This project is an independent, community-maintained packaging and integration project. It is not affiliated with, endorsed by, certified by, or officially supported by the Estonian Information System Authority (RIA), the Estonian Government, or the upstream Open-EID and Web eID projects.

## Security-sensitive software

This software interacts with electronic identity credentials, authentication systems, smart cards, cryptographic operations and legally significant digital signatures.

The software has not undergone independent security certification or formal security auditing unless explicitly documented otherwise.

No representation or warranty is made regarding its security, reliability, correctness, availability, regulatory compliance or suitability for any particular purpose.

## Disclaimer of warranty

The software, associated packages, installation scripts, integration components and documentation are provided on an "AS IS" and "AS AVAILABLE" basis, without warranties or conditions of any kind, whether express, implied or statutory, to the maximum extent permitted by applicable law.

## Limitation of liability

To the maximum extent permitted by applicable law, the authors, maintainers, contributors and distributors shall not be liable for any direct, indirect, incidental, special, consequential or other damages arising from the installation, use, misuse, malfunction, unavailability or inability to use this software.

This includes, without limitation:

- Identity theft or impersonation.
- Unauthorised authentication or digital signing.
- Compromise of electronic identity credentials.
- Loss or disclosure of personal or confidential information.
- Financial or commercial losses.
- Invalid, failed or unintended digital signatures.
- Security vulnerabilities and unauthorised system access.
- Loss of access to electronic services.
- System malfunction, data loss or business interruption.
- Damage resulting from third-party software or dependencies.

## User responsibility

Users are responsible for evaluating the suitability of this software for their intended use, maintaining a secure operating environment, installing security updates and independently verifying security-sensitive operations.

For officially supported or security-critical environments, users should consider the software distributions and configurations recommended by RIA.

## Third-party components

Upstream software and bundled dependencies remain subject to their respective licences and copyright notices.

## Applicable law

Nothing in this disclaimer excludes or restricts liability where such exclusion or restriction is prohibited by applicable law.

This disclaimer supplements the warranty and liability provisions of the applicable open-source licence and does not modify or restrict the rights granted under that licence.
