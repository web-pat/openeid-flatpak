"""Offline packaging/host checks and a separately gated, no-card runtime probe."""

import json
import os
from pathlib import Path
import shutil
import selectors
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
APP = "eu.webeid.WebEid"
FIREFOX_ID = "{e68418bc-f2b0-4459-a9ea-3e72b6751b07}"
CHROME_IDS = {
    "chrome-extension://gnmckgbandlkacikdndelhfghdejfido/",
    "chrome-extension://ncibgoaomkmdpilpocfeponihegamlic/",
}


def frame(obj):
    data = json.dumps(obj).encode()
    return struct.pack("=I", len(data)) + data


def decode_frames(data):
    result = []
    while data:
        if len(data) < 4:
            raise ValueError("unframed stdout")
        n, = struct.unpack_from("=I", data)
        if not 0 < n <= len(data) - 4:
            raise ValueError("invalid native-message length")
        result.append(json.loads(data[4:4+n].decode()))
        data = data[4+n:]
    return result


def read_exact(stream, size, timeout=15):
    deadline = time.monotonic() + timeout
    data = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(stream, selectors.EVENT_READ)
        while len(data) < size:
            if not selector.select(max(0, deadline - time.monotonic())):
                raise TimeoutError("timed out waiting for child stdout")
            part = os.read(stream.fileno(), size - len(data))
            if not part:
                raise EOFError("unexpected child exit")
            data.extend(part)
    return bytes(data)


class PrivateHome(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="webeid-tests-")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home with spaces"
        self.addCleanup(os.umask, os.umask(0o077))
        self.home.mkdir(mode=0o700)
        self.env = {
            "HOME": str(self.home),
            "PATH": os.defpath,
            "LC_ALL": "C",
            "XDG_DATA_HOME": str(self.home / ".local/share"),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "XDG_STATE_HOME": str(self.home / ".local/state"),
            "XDG_CACHE_HOME": str(self.home / ".cache"),
        }

    def invoke(self, argv, *, data=None, check=True):
        p = subprocess.run(argv, env=self.env, cwd=ROOT, input=data or b"",
                           capture_output=True, timeout=30)
        if check:
            self.assertEqual(p.returncode, 0, f"{argv}: {p.stderr!r} {p.stdout!r}")
        return p


class ManifestTests(unittest.TestCase):
    def test_sandbox_and_pinned_sources(self):
        candidates = [p for p in (ROOT / "manifests").glob(APP + ".*")
                      if p.suffix in (".json", ".yaml", ".yml")]
        self.assertEqual(len(candidates), 1, candidates)
        p, = candidates
        if p.suffix == ".json":
            manifest = json.loads(p.read_text())
        else:
            import yaml
            manifest = yaml.safe_load(p.read_text())
        self.assertEqual(manifest.get("app-id", manifest.get("id")), APP)
        flags = manifest["finish-args"]
        self.assertIn("--socket=pcsc", flags)
        for flag in flags:
            self.assertNotIn(flag, ("--share=network", "--device=all", "--socket=session-bus",
                                    "--socket=system-bus", "--talk-name=org.freedesktop.Flatpak"))
            self.assertFalse(flag.startswith(("--filesystem=host", "--filesystem=home")), flag)
        self.assertEqual(manifest["runtime"], "org.kde.Platform")
        self.assertEqual(manifest["sdk"], "org.kde.Sdk")
        self.assertEqual(manifest["command"], "web-eid")
        modules = manifest["modules"]
        self.assertTrue(modules)
        def verify_module(module, base):
            if isinstance(module, str):
                module_path = base / module
                import yaml
                module = yaml.safe_load(module_path.read_text())
                base = module_path.parent
            for child in module.get("modules", []):
                verify_module(child, base)
            for source in module.get("sources", []):
                if isinstance(source, dict) and "url" in source:
                    if source["type"] == "git":
                        self.assertRegex(source.get("commit", ""), r"^[a-f0-9]{40}$")
                    else:
                        self.assertRegex(source.get("sha256", ""), r"^[a-f0-9]{64}$")
        for module in modules:
            verify_module(module, p.parent)


class FixtureLauncherTests(PrivateHome):
    """Run the launcher with only its absolute Flatpak path replaced, in a copy."""

    def setUp(self):
        super().setUp()
        launcher = ROOT / "integration/launcher/web-eid"
        self.assertTrue(os.access(launcher, os.X_OK))
        stub = Path(self.home.parent) / "fixture-flatpak"
        stub.write_text(
            "#!/usr/bin/python3\n"
            "import json,os,signal,sys\n"
            "with open(os.environ['HOME'] + '/argv','w') as f: json.dump(sys.argv[1:],f)\n"
            "if sys.argv[-1] == 'wait':\n"
            "    print(os.getpid(), flush=True)\n"
            "    signal.pause()\n"
            "sys.stdout.buffer.write(sys.stdin.buffer.read())\n"
            "sys.exit(37)\n")
        stub.chmod(0o700)
        source = launcher.read_text()
        self.assertEqual(source.count("/usr/bin/flatpak"), 1)
        self.launcher = self.home / "launcher"
        import shlex
        self.launcher.write_text(source.replace("/usr/bin/flatpak", shlex.quote(str(stub))))
        self.launcher.chmod(0o700)

    def test_exact_stream_argv_and_exit(self):
        args = ["chrome-extension://example/", "", "a b", '$(touch "$HOME/expanded")']
        data = frame({"command": "quit", "arguments": {}}) + b"\x00\xff\n"
        p = self.invoke([self.launcher, *args], data=data, check=False)
        self.assertEqual(p.stdout, data)
        self.assertEqual(p.returncode, 37)
        self.assertEqual(json.loads((self.home / "argv").read_text()),
                         ["run", "--command=web-eid", APP, *args])
        self.assertFalse((self.home / "expanded").exists())

    def test_exec_and_sigterm(self):
        with subprocess.Popen([self.launcher, "wait"], env=self.env, stdout=subprocess.PIPE,
                              start_new_session=True) as p:
            try:
                self.assertEqual(read_exact(p.stdout, len(str(p.pid))+1), f"{p.pid}\n".encode())
                p.terminate()
                self.assertEqual(p.wait(timeout=3), -signal.SIGTERM)
            finally:
                if p.poll() is None:
                    os.killpg(p.pid, signal.SIGKILL)


class FixtureInstallerTests(PrivateHome):
    def setUp(self):
        super().setUp()
        self.ff = self.home / ".mozilla/native-messaging-hosts/eu.webeid.json"
        self.chrome = self.home / ".config/google-chrome/NativeMessagingHosts/eu.webeid.json"
        self.chromium = self.home / ".config/chromium/NativeMessagingHosts/eu.webeid.json"
        self.bin = self.home.parent / "bin"
        self.bin.mkdir()
        self.env["PATH"] = str(self.bin) + ":" + os.defpath
        # Never allow these tests to install/uninstall real apps or access a real reader.
        self.fake("flatpak", 'test "$1" = info || exit 99\nexit 0')
        self.env["PCSCLITE_CSOCK_NAME"] = str(self.home.parent / "pcsc.sock")
        self.fake("pcsc_scan", 'test "$1" = -r')

    def fake(self, name, body):
        exe = self.bin / name
        exe.write_text("#!/bin/sh\n" + body + "\n")
        exe.chmod(0o700)

    def script(self, name, *args, check=True):
        return self.invoke([ROOT / f"scripts/{name}.sh", "--user", *args], check=check)

    def install(self, *args, check=True):
        return self.script("install", "--integration-only", *args, check=check)

    def test_registration_idempotence_and_removal(self):
        self.install("--dry-run")
        self.assertEqual(list(self.home.iterdir()), [])
        self.install()
        paths = []
        for manifest in (self.ff, self.chrome, self.chromium):
            entry = json.loads(manifest.read_bytes())
            self.assertEqual(entry["name"], "eu.webeid")
            self.assertEqual(entry["type"], "stdio")
            if manifest == self.ff:
                self.assertEqual(entry["allowed_extensions"], [FIREFOX_ID])
                self.assertNotIn("allowed_origins", entry)
            else:
                self.assertCountEqual(entry["allowed_origins"], CHROME_IDS)
                self.assertNotIn("allowed_extensions", entry)
            path = Path(entry["path"])
            self.assertTrue(path.is_absolute() and path.is_relative_to(self.home))
            self.assertTrue(path.is_file() and os.access(path, os.X_OK))
            self.assertEqual(path.read_bytes(), (ROOT / "integration/launcher/web-eid").read_bytes())
            paths.extend([manifest, path])
        def snapshot():
            return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in set(paths)}
        first = snapshot()
        self.install()
        self.assertEqual(snapshot(), first)
        self.script("uninstall", "--dry-run")
        self.assertEqual(snapshot(), first)
        sentinel = self.ff.with_name("other-host.json")
        sentinel.write_text("unrelated registration")
        self.script("uninstall")
        self.script("uninstall")
        self.assertTrue(all(not p.exists() for p in paths))
        self.assertEqual(sentinel.read_text(), "unrelated registration")

    def test_conflict_requires_consent_and_restores_original(self):
        self.ff.parent.mkdir(parents=True)
        original = b'{"path": "/official/host"}\n'
        self.ff.write_bytes(original)
        self.ff.chmod(0o600)
        self.assertNotEqual(self.install(check=False).returncode, 0)
        self.assertEqual(self.ff.read_bytes(), original)
        self.assertFalse(self.chrome.exists())
        self.install("--replace")
        self.assertNotEqual(self.ff.read_bytes(), original)
        self.install()
        self.script("uninstall")
        self.assertEqual(self.ff.read_bytes(), original)
        self.assertEqual(self.ff.stat().st_mode & 0o777, 0o600)

    def test_uninstaller_preserves_modified_registration(self):
        self.install()
        self.chrome.write_text("edited by user")
        self.assertNotEqual(self.script("uninstall", check=False).returncode, 0)
        self.assertEqual(self.chrome.read_text(), "edited by user")

    def test_custom_browser_directory(self):
        dest = self.home / 'custom "browser"/hosts'
        self.install("--firefox-dir", dest)
        self.assertFalse(self.ff.exists())
        self.assertEqual(json.loads((dest / self.ff.name).read_text())["allowed_extensions"],
                         [FIREFOX_ID])
        self.script("uninstall")
        self.assertFalse((dest / self.ff.name).exists())

    def test_missing_runtime_and_pcscd_reported(self):
        self.install()
        self.fake("flatpak", 'case "$*" in *org.kde.Platform*) exit 1;; esac\ntest "$1" = info')
        p = self.script("doctor", check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn(b"missing Flatpak ref: org.kde.Platform", p.stderr)
        self.assertIn(b"missing pcscd socket", p.stderr)
        plan = self.script("install", "--dry-run")
        self.assertIn(b"required runtime missing", plan.stdout)

    def test_no_reader_fixture(self):
        self.install()
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind(self.env["PCSCLITE_CSOCK_NAME"])
            p = self.script("doctor", check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn(b"no reader enumerated", p.stderr)

    def fixture_bundle(self, app_id):
        # Empty offline build: no app, runtime deployment, network or credentials.
        binary = shutil.which("flatpak", path=os.defpath)
        if not binary:
            self.skipTest("flatpak CLI needed to construct a real bundle-format fixture")
        base = self.home.parent / "bundle-work"
        tree = base / "tree"
        (tree / "files/bin").mkdir(parents=True)
        (tree / "metadata").write_text(f"[Application]\nname={app_id}\n"
            "runtime=org.kde.Platform/x86_64/6.11\nsdk=org.kde.Sdk/x86_64/6.11\ncommand=noop\n")
        self.invoke([binary, "build-finish", tree])
        self.invoke([binary, "build-export", "--arch=x86_64", base / "repo", tree, "stable"])
        bundle = base / "fixture.flatpak"
        self.invoke([binary, "build-bundle", "--arch=x86_64", base / "repo", bundle, app_id, "stable"])
        return bundle

    def test_wrong_bundle_refused_before_any_app_changes(self):
        self.fake("flatpak", 'test "$1" = info || echo "$@" >> "$HOME/mutations"\nexit 1')
        bundle = self.fixture_bundle("org.example.Other")
        p = self.script("install", "--bundle", bundle, check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn(b"wrong bundle ref", p.stderr)
        self.assertFalse((self.home / "mutations").exists())
        self.assertFalse(self.ff.exists())

    def install_app_fixture(self):
        state = self.home / "fake-flatpak"
        state.mkdir()
        digi = state / "ee.ria.qdigidoc4"
        digi.touch()
        (state / "origin").write_text("fixture-origin")
        self.fake("flatpak", """
cd "$HOME/fake-flatpak" || exit 99
case "$1:$2:$3" in
    info:--user:app/eu.webeid.WebEid/x86_64/stable)
        test -f eu.webeid.WebEid || exit 1
        printf '%s\\n%s\\n%064d\\n' "$3" "$(cat origin)" 1 ;;
    info:--user:org.kde.Platform//*) test -f runtime ;;
    info:--user:*) test -f "$3" ;;
    info:--system:*) exit 1 ;;
    install:--user:-y)
        case "$4:$5" in
            flathub:org.kde.Platform//*) touch runtime ;;
            --bundle:*) touch eu.webeid.WebEid ;;
            *) exit 98 ;;
        esac ;;
    uninstall:--user:-y) test "$4" = app/eu.webeid.WebEid/x86_64/stable && rm eu.webeid.WebEid ;;
    *) exit 97 ;;
esac""")
        bundle = self.fixture_bundle(APP)
        self.script("install", "--bundle", bundle)
        self.assertTrue((state / APP).exists())
        return state

    def test_removal_of_new_app_but_not_reused_app_or_runtime(self):
        state = self.install_app_fixture()
        self.script("uninstall")
        self.assertTrue((state / APP).exists())
        self.script("uninstall", "--remove-apps")
        self.assertFalse((state / APP).exists())
        self.assertTrue((state / "ee.ria.qdigidoc4").exists() and (state / "runtime").exists())

    def test_do_not_remove_changed_origin(self):
        state = self.install_app_fixture()
        (state / "origin").write_text("replacement")
        self.script("uninstall", "--remove-apps")
        self.assertTrue((state / APP).exists())

    def test_retry_after_interruption_at_backup_and_restore(self):
        # Run the production code in a child. Simulate a crash immediately after
        # the successful syscall, not a reconstruction of its inventory format.
        driver = """
import os,runpy,sys
script, action, syscall, dest = sys.argv[1:5]
original = getattr(os, syscall)
def stop_after(src, dst, *a, **kw):
    result = original(src, dst, *a, **kw)
    if str(dst) == dest:
        os._exit(79)
    return result
setattr(os, syscall, stop_after)
sys.argv = [script, action, '--user', *sys.argv[5:]]
runpy.run_path(script, run_name='__main__')
"""
        def interrupted(action, syscall, dest, *opts):
            p = self.invoke([sys.executable, "-I", "-c", driver, ROOT / "scripts/host.py",
                             action, syscall, dest, *opts], check=False)
            self.assertEqual(p.returncode, 79, p.stderr)
        self.ff.parent.mkdir(parents=True)
        self.ff.write_text("foreign host")
        backup = self.ff.with_name(self.ff.name + ".openeid-flatpak-backup")
        interrupted("install", "link", backup, "--integration-only", "--replace")
        self.install("--replace")
        self.assertEqual(backup.read_text(), "foreign host")
        interrupted("uninstall", "replace", self.ff)
        self.script("uninstall")
        self.assertFalse(backup.exists())
        self.assertEqual(self.ff.read_text(), "foreign host")

    def test_system_mode_staged_directory_permissions(self):
        # Exercise --system's umask policy with the real writer, never root or
        # real system destinations. Stub *only* the privilege gate and layout.
        driver = """
import copy, importlib.util, os, sys
from unittest import mock
spec = importlib.util.spec_from_file_location('host_fixture', sys.argv[1])
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)
real_layout = host.Layout
real_uid = os.geteuid()
def stage(args):
    a = copy.copy(args)
    a.system = False
    return real_layout(a)
def uids():
    yield 0  # one simulated authorization, never change actual process privileges
    while True:
        yield real_uid
sys.argv = [sys.argv[1], 'install', '--system', '--integration-only']
os.umask(0o077)
with mock.patch.object(host, 'Layout', stage), mock.patch.object(os, 'geteuid', side_effect=uids()):
    sys.exit(host.main())
"""
        self.invoke([sys.executable, "-I", "-c", driver, ROOT / "scripts/host.py"])
        self.assertEqual(self.ff.parent.stat().st_mode & 0o777, 0o755)
        launcher = Path(json.loads(self.ff.read_text())["path"])
        self.assertEqual(launcher.parent.stat().st_mode & 0o777, 0o755)
        inventory = self.home / ".local/state/openeid-flatpak"
        self.assertEqual(inventory.stat().st_mode & 0o777, 0o700)


@unittest.skipUnless(os.environ.get("WEBEID_REAL_RUNTIME") == "1",
                     "real installed Flatpak not requested (WEBEID_REAL_RUNTIME=1)")
class InstalledRuntimeTests(PrivateHome):
    def setUp(self):
        super().setUp()
        self.flatpak = shutil.which("flatpak", path=self.env["PATH"])
        self.assertIsNotNone(self.flatpak, "real probe requested, but flatpak was not found")
        # Permit discovery of an explicitly selected user installation without using
        # its HOME as the host-script test profile.
        if "FLATPAK_USER_DIR" in os.environ:
            self.env["FLATPAK_USER_DIR"] = os.environ["FLATPAK_USER_DIR"]
        for key in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"):
            if key in os.environ:
                self.env[key] = os.environ[key]
        self.invoke([self.flatpak, "info", APP])

    def test_real_native_version_and_quit(self):
        argv = [self.flatpak, "run", "--die-with-parent", "--nosocket=pcsc",
                "--env=QT_QPA_PLATFORM=offscreen", APP]
        with subprocess.Popen(argv, env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              bufsize=0) as p:
            try:
                n, = struct.unpack("=I", read_exact(p.stdout, 4))
                self.assertTrue(0 < n <= 8192, f"invalid greeting length: {n}")
                version = json.loads(read_exact(p.stdout, n))
                self.assertIsInstance(version["version"], str)
                self.assertTrue(version["version"])
                out, _ = p.communicate(frame({"command": "quit", "arguments": {}}), timeout=15)
                self.assertEqual(decode_frames(out), [{}])
                self.assertEqual(p.returncode, 0)
            finally:
                if p.poll() is None:
                    p.kill()

    def test_real_runtime_linkage(self):
        p = self.invoke([self.flatpak, "run", "--command=ldd", APP, "/app/bin/web-eid"])
        self.assertNotIn(b"not found", p.stdout + p.stderr)
        self.assertIn(b"libQt6", p.stdout)

    def test_real_invalid_request(self):
        self.assert_native_rejection(frame({"arguments": {}}),
                                     b"does not contain a 'command' string")

    def test_real_invalid_origin(self):
        self.assert_native_rejection(frame({"command": "get-signing-certificate",
                                            "arguments": {"origin": "http://example.invalid"}}),
                                     b"origin scheme has to be https or wss")

    def assert_native_rejection(self, request, reason):
        # Upstream shows a modal fatal-error dialog before writing an error frame.
        # Verify its specific rejection on stderr, then stop it (no display/reader).
        argv = [self.flatpak, "run", "--die-with-parent", "--nosocket=pcsc",
                "--env=QT_QPA_PLATFORM=offscreen", APP]
        with subprocess.Popen(argv, env=self.env, stdin=subprocess.PIPE, stderr=subprocess.PIPE,
                              stdout=subprocess.DEVNULL, bufsize=0) as p:
            try:
                p.stdin.write(request)
                output = b""
                deadline = time.monotonic() + 15
                with selectors.DefaultSelector() as selector:
                    selector.register(p.stderr, selectors.EVENT_READ)
                    while reason not in output and len(output) < 65536:
                        if not selector.select(max(0, deadline - time.monotonic())):
                            break
                        chunk = os.read(p.stderr.fileno(), 4096)
                        if not chunk:
                            break
                        output += chunk
                self.assertIn(reason, output)
            finally:
                if p.poll() is None:
                    p.kill()


if __name__ == "__main__":
    unittest.main(verbosity=2)
