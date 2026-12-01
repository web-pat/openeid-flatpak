"""Opt-in local Firefox Web eID status probe. See firefox-discovery.md."""
import argparse
import http.server
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse


PAGE = b"""<!doctype html><title>Local no-card Web eID fixture</title><script>
window.addEventListener('message', e => {
  if (e.source === window && e.origin === location.origin &&
      ['web-eid:status-success','web-eid:status-failure'].includes(e.data?.action)) {
    fetch('/result?' + new URLSearchParams({action:e.data.action,extension:e.data.extension||'',
      nativeApp:e.data.nativeApp||'',code:e.data.error?.code||''}));
  }
});
setInterval(() => window.postMessage({action:'web-eid:status',libraryVersion:'2.2.0'},
  location.origin), 2000);
</script>"""


def worker(browser, expected):
    results = []

    class Page(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/result?"):
                results.append(dict(urllib.parse.parse_qsl(self.path.split("?", 1)[1])))
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(PAGE if self.path == "/" else b"")

        def log_message(self, *args):
            pass

    with http.server.HTTPServer(("127.0.0.1", 0), Page) as server:
        server.timeout = 1
        url = f"http://127.0.0.1:{server.server_port}/"
        with subprocess.Popen([browser, "--no-remote", "--headless", "--profile",
                               str(Path.home() / "profile"), url]) as p:
            try:
                deadline = time.monotonic() + 40
                while not results and p.poll() is None and time.monotonic() < deadline:
                    server.handle_request()
            finally:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
    if not results:
        sys.exit("No status result: check native Firefox and system signed extension availability.")
    r = results[0]
    print(json.dumps(r), flush=True)
    if expected == "negative":
        if (r.get("action"), r.get("code")) != ("web-eid:status-failure", "ERR_WEBEID_NATIVE_UNAVAILABLE"):
            sys.exit("Negative control failed; do not attribute any version to this launcher.")
    elif r.get("action") != "web-eid:status-success" or r.get("nativeApp") != expected or not r.get("extension"):
        sys.exit("Positive control failed.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", choices=("firefox", "firefox-esr"), required=True)
    parser.add_argument("--installation", type=Path, required=True,
                        help="disposable Flatpak user installation outside HOME, containing app and runtime")
    parser.add_argument("--expect-version", required=True, help="exact nativeApp version from the build")
    args = parser.parse_args()
    browser = "/usr/bin/" + args.browser
    install = args.installation.resolve(strict=True)
    if not install.is_relative_to("/tmp") or not (install / "repo/config").is_file():
        sys.exit("Expected a disposable local-only Flatpak installation beneath /tmp.")
    if os.geteuid() == 0:
        sys.exit("Use an ordinary desktop account, not root.")
    bwrap = shutil.which("bwrap")
    if not bwrap or not os.access(browser, os.X_OK):
        sys.exit("Selected native Firefox and bubblewrap must already be installed.")
    root = Path(__file__).resolve().parents[1]
    for mode in ("negative", "positive"):
        # A *direct* child of sticky /tmp: group-writable build workspaces may
        # (correctly) be rejected as installation parents by scripts/install.sh.
        with tempfile.TemporaryDirectory(prefix="webeid-browser-", dir="/tmp") as tmp:
            stage = Path(tmp)
            home, run = stage / "home", stage / "run"
            for d in (home, home / "profile", run):
                d.mkdir(mode=0o700)
            env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
            if mode == "positive":
                subprocess.run([root / "scripts/install.sh", "--user", "--integration-only"],
                               env=env, check=True)
            probe = stage / "probe.py"
            shutil.copyfile(__file__, probe)
            cmd = [bwrap, "--die-with-parent", "--new-session", "--unshare-net", "--unshare-ipc",
                   "--unshare-pid", "--ro-bind", "/", "/", "--proc", "/proc", "--dev", "/dev"]
            for path in ("/home", "/root", str(Path.home()), "/tmp", "/run", "/media", "/mnt",
                         "/usr/lib/mozilla/native-messaging-hosts",
                         "/usr/lib64/mozilla/native-messaging-hosts"):
                if Path(path).is_dir():
                    cmd.extend(["--tmpfs", path])
            if Path("/usr/bin/web-eid").is_file():
                cmd.extend(["--ro-bind", "/dev/null", "/usr/bin/web-eid"])
            cmd.extend(["--bind", tmp, tmp, "--ro-bind", str(install), str(install),
                        "--chdir", tmp, "/usr/bin/env", "-i", *[f"{k}={v}" for k, v in env.items()],
                        f"XDG_RUNTIME_DIR={run}", f"FLATPAK_USER_DIR={install}",
                        "QT_QPA_PLATFORM=offscreen", "dbus-run-session", "--", "/usr/bin/python3",
                        str(probe), "--worker", browser,
                        "negative" if mode == "negative" else args.expect_version])
            print(f"{browser}: {mode} control", flush=True)
            subprocess.run(cmd, check=True, timeout=60, cwd="/")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"] and Path(__file__).parent == Path.cwd() == Path.home().parent \
            and Path.cwd().parent == Path("/tmp") and Path.cwd().name.startswith("webeid-browser-"):
        worker(*sys.argv[2:])
    else:
        main()
