The two templates are unchanged from `install/` in [web-eid-app v2.10.0](https://github.com/web-eid/web-eid-app/tree/9fbc92585d7597be50c7625c9e2dfd2b651dbdbe/install)
(MIT, see LICENSE here). Only the JSON string containing `@WEBEID_PATH@` is substituted on the host. Review IDs and diff both files on every upstream update.

[Mozilla](https://github.com/mozilla-firefox/firefox/blob/main/toolkit/xre/nsXREDirProvider.cpp)
forces the legacy `.mozilla` root for native manifests independently of the profile.
[Chromium](https://chromium.googlesource.com/chromium/src/+/main/chrome/common/chrome_paths.cc)
appends `NativeMessagingHosts` to its [user-data directory](https://chromium.googlesource.com/chromium/src/+/main/docs/user_data_dir.md).
For browser-specific `--user-data-dir` or `CHROME_USER_DATA_DIR` settings, pass the corresponding **manifest directory** explicitly: the installer cannot infer which launch settings each browser uses.
