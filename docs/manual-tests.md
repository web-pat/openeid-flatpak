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
