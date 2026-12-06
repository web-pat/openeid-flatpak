# Manual acceptance matrix

Most manual checks passed on Debian 13 with native Firefox ESR, but the
full end-to-end checklist has not passed. Debian 13 Chromium and Fedora
native Firefox remain design targets with checks pending. PikaOS and Ubuntu
are outside this matrix's scope. Use RIA's official ID software installer on
[Ubuntu releases supported by RIA](https://www.id.ee/en/id-software/id-software-computers/supported-operating-systems).
The [historical PikaOS Firefox result](verification.md#browser-discovery)
covered browser discovery only.

A package build, mock test or diagnostic pass does not establish real-card
compatibility. Run each column with the user present,
an Estonian test ID, its authorized PINs, and disposable test data only.
Never collect PINs. Verify the demo origin before proceeding and never sign
a document on someone else's behalf.

| # | Check and expected result | Debian 13 Firefox ESR | Debian 13 Chromium | Fedora native Firefox |
|---|---|---|---|---|
| 1 | On a clean host, install without configuring any RIA Ubuntu repositories. | Passed | Pending | Pending |
| 2 | Install and launch without installing host Qt6; the app uses the Flatpak runtime. | Passed | Pending | Pending |
| 3 | Connect reader; host PC/SC recognizes it. | Passed | Pending | Pending |
| 4 | Insert Estonian ID card; DigiDoc4 recognizes the card. Do not record personal data. | Passed | Pending | Pending |
| 5 | Official Web eID extension detects the native host in this browser. | Passed | Pending | Pending |
| 6 | Use PIN1 for test authentication at <https://emta.ee/>; confirm success. | Passed | Pending | Pending |
| 7 | Use PIN2 for test signing at the Web eID demo (<https://web-eid.eu/>); confirm the demo reports success. | Pending | Pending | Pending |
| 8 | Check PIN dialogs are visible, readable, show the intended operation, accept input and cancel cleanly. | Passed | Pending | Pending |
| 9 | In DigiDoc4 sign a disposable document with the test card; reopen the resulting container. | Pending | Pending | Pending |
| 10 | Encrypt test data for the test card and decrypt it; compare the recovered contents. | Pending | Pending | Pending |
| 11 | Validate the test signature in DigiDoc4; verify the expected signer and validation result. | Pending | Pending | Pending |
| 12 | Remove/reinsert the card, including mid-operation; expect a clean failure then recovery. Repeat with multiple readers; confirm the intended card is used. | Passed | Pending | Pending |
| 13 | Update app/runtime and integration; confirm registration remains correct and repeat browser detection and test auth. | Pending | Pending | Pending |
| 14 | Uninstall integration; verify only owned files are removed, previous configuration is restored as applicable, and unrelated software still works. | Pending | Pending | Pending |

For each run record date, project revision, OS and browser package/version,
extension, Flatpak app/runtime commits, reader model, pass/fail for each
step, and any redacted failure reason. Mark omitted checks pending rather
than inferring results from another browser on the same host.

## Pending path permission validation

These are expected results for the host path checks, not test results.
Keep the historical browser and card outcomes above separate. Use ordinary
user scope and a disposable account, VM or path tree; do not change
permissions on a live home or browser directory to create a test case.
Record the revision, filesystem and ACL support, caller's `umask`, redacted
path ownership/modes/effective ACLs, exit status, and which layer failed.

### Staged registration (pending)

Point `HOME`, the XDG paths and any browser directory overrides into a
disposable tree, starting each case with clean fixtures. Use
`./scripts/install.sh --user --integration-only --dry-run`, then repeat
without `--dry-run` where appropriate. This exercises the installer without
installing any Flatpak apps. Run `./scripts/doctor.sh --user` with the same
environment and browser overrides; check the host-file diagnostics
separately from missing Flatpak refs or PC/SC failures. Use the same state
location for `./scripts/uninstall.sh --user --dry-run` and actual removal.
Check that dry-runs do not write registration or state and that test runs
do not touch existing permissions, ownership or ACLs.

| Fixture | Expected result (pending) |
|---|---|
| Trusted `0755` and `0700` ancestors, with some target directories absent, under shell `umask 0002` and separately `umask 0022` | The install, rerun and uninstall work with either umask. Newly created paths are not writable by untrusted users; launcher and manifests have the expected contents and modes, and inventory is private. |
| Plain `0775` on the invoking user's `~/.local` and `~/.mozilla`, with no extended access ACL on an allowlisted mount, in non-root `--user` scope | Registration, host-file diagnostics and removal accept both paths. Check the security warning identifies the group-writable paths and the risk to browser integration. Modes and ownership remain unchanged; acceptance does not establish that either group is private. |
| Apparent `0775` from `group::r-x` and `mask::rwx` on an allowlisted mount, in non-root `--user` scope, on an ancestor owned by the invoking user, without effective write for any named user/group or others | Confirm that mode bits report `0775` and `getfacl` shows no effective group write. Registration, host-file diagnostics and removal accept the path without altering the ACL. The same apparent group write does not qualify on a root-owned ancestor, in system scope, or on a mount outside the allowlist. |
| Plain `0775` on a root-owned path, in system scope, or on a mount outside the allowlist; an invalid or unreadable access ACL on an apparently group-writable path; an access ACL with effective write for the owning group or any named user/group (including a named UID matching the invoking user or `0`); non-sticky world write; a symlink or an untrusted owner | Reject the path, including when the immediate output directory is itself private. Check there is no launcher or manifest published into the unsafe tree, and no existing registration or backup overwritten. |
| Default ACL on a parent where the installer would create an entry, with and without effective write for the owning group, a named user/group, or others | Reject the effective grant during install dry-run and actual install. A default ACL without such a grant is not itself a reason to reject the path. |
| Trusted-owned sticky shared directory, with and without a pre-existing safe child | Traverse via the validated child only. Reject direct output, creation of a missing child, and traversal through a symlink or untrusted child. |
| Conflicting registration or saved backup with group or other write mode bits (for example `0664` or `0646`), under a safe parent | Install with `--replace` refuses the unsafe conflict. Uninstall refuses to restore the unsafe backup and preserves existing files. |

For the safe ACL case, run in non-root `--user` scope on an ACL-capable
mount from the [allowlist](architecture.md#host-path-trust) (ext2/ext3/ext4,
XFS, Btrfs, tmpfs or F2FS). Start with a clean `0755` fixture ancestor
owned by that same user (not the inventory directory) and apply
`setfacl -m g::r-x,m::rwx "$parent"` to produce apparent `0775`.

Also test removal after making an ancestor of a previously accepted
launcher or browser manifest unsafe. Host-file diagnostics should flag
the affected file, and uninstall should preserve tracked files and backups
rather than write or restore through that path. Restore the fixture to a
safe state before cleanup.

### Genuine desktop installation (pending)

1. On a disposable native-browser desktop, use the normal account and its
   real browser lookup paths. With a trusted bundle and safe ancestors, run
   the full installer dry-run and then install as in the
   [user guide](user-guide.md), not `--integration-only`. Repeat in clean
   environments under `0002` and `0022`; on an allowlisted filesystem with
   ACL support, include plain user-owned `0775` for `~/.local` and
   `~/.mozilla`, and the safe ACL case.
2. Verify the intended Flatpak deployment and run `make doctor` (or
   `./scripts/doctor.sh` with the same path overrides). For alternate XDG
   data/state paths, verify where the launcher, inventory and Flatpak
   deployment actually ended up. Check PC/SC diagnostics separately.
3. Fully restart the native browser and verify extension discovery in the
   real lookup directory. Firefox's profile setting does not move its
   `$HOME/.mozilla` lookup. If testing Chromium with a custom user-data
   root, pass the matching `--user-data-dir` to the browser. A staging
   success or successful doctor alone does not demonstrate discovery.
4. Run uninstall dry-run and uninstall using the same scope and XDG state
   path. Verify that tracked registrations are gone or restored, unrelated
   files and apps remain, existing directory permissions are unchanged,
   and a restarted browser no longer discovers this registration (or
   correctly uses the restored one). Record card operation checks separately.
