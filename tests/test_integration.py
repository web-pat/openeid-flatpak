"""Offline packaging/host checks and a separately gated, no-card runtime probe."""

import errno
import json
import os
from pathlib import Path
import re
import shutil
import selectors
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock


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

    def invoke(self, argv, *, data=None, check=True, umask=-1):
        p = subprocess.run(argv, env=self.env, cwd=ROOT, input=data or b"",
                           capture_output=True, timeout=30, umask=umask)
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

    def script(self, name, *args, check=True, umask=-1):
        return self.invoke([ROOT / f"scripts/{name}.sh", "--user", *args], check=check, umask=umask)

    def install(self, *args, check=True, umask=-1):
        return self.script("install", "--integration-only", *args, check=check, umask=umask)

    def policy_directory(self, name, mode):
        # Do not let the usual 0700 fixture ancestor hide the permission
        # topology under test. Only disposable directories are ever exposed.
        self.home.parent.chmod(0o711)
        path = self.home.parent / name
        path.mkdir(mode=0o700)
        path.chmod(mode)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)
        return path

    def set_acl(self, path, *, group, mask, expected_mode, named_user=None, named_group=None,
                owner=7, default=False):
        # Linux's POSIX ACL xattr ABI, using stdlib and the real kernel/filesystem.
        if not hasattr(os, "setxattr"):
            self.skipTest("Linux xattr support unavailable")
        attr = "system.posix_acl_default" if default else "system.posix_acl_access"
        undefined = 0xffffffff
        entries = [(0x01, owner, undefined)]  # ACL_USER_OBJ
        if named_user is not None:
            uid, perms = named_user
            entries.append((0x02, perms, uid))  # ACL_USER
        entries.append((0x04, group, undefined))  # ACL_GROUP_OBJ
        if named_group is not None:
            gid, perms = named_group
            entries.append((0x08, perms, gid))  # ACL_GROUP
        entries.extend([(0x10, mask, undefined), (0x20, 5, undefined)])  # ACL_MASK, ACL_OTHER
        acl = struct.pack("<I", 2) + b"".join(struct.pack("<HHI", *e) for e in entries)
        try:
            os.setxattr(path, attr, acl)
        except OSError as exc:
            if exc.errno not in (errno.ENOSYS, errno.EOPNOTSUPP):
                raise
            self.skipTest(f"{attr} unsupported on fixture filesystem: {exc}")
        self.assertEqual(os.getxattr(path, attr), acl)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), expected_mode)

    def assert_rejected_directory(self, dest, offending=None, diagnostic=None):
        for options in (("--dry-run",), ()):
            with self.subTest(dry_run=bool(options)):
                p = self.install("--firefox-dir", dest, *options, check=False)
                self.assertNotEqual(p.returncode, 0, p.stdout)
                self.assertIn(os.fsencode(offending or dest), p.stderr)
                if diagnostic:
                    self.assertRegex(p.stderr, diagnostic)
                self.assertFalse((dest / self.ff.name).exists())
                self.assertFalse(self.chrome.exists())
                self.assertFalse(self.chromium.exists())
                self.assertFalse((Path(self.env["XDG_DATA_HOME"]) /
                                  "openeid-flatpak/web-eid").exists())

    def directory_policy_probe(self, dest, scenario):
        # Simulate records/errors that an ordinary test account cannot provide
        # via the actual kernel. The directory, ACL, and CLI remain real.
        driver = """
import errno, grp, io, os, pwd, runpy, sys
from contextlib import ExitStack
from unittest import mock
script, directory, scenario = sys.argv[1:]
ref = os.stat(directory)
real_stat, real_fstat = os.stat, os.fstat
uid = os.geteuid()
foreign_uid = next(n for n in (65534, 65533) if n != uid)
gid = ref.st_gid
foreign_gid = next(n for n in range(61000, 62000) if n not in [gid, *os.getgroups()])
group_gid = foreign_gid if scenario == 'foreign-group' else gid
def is_fixture(st):
    return (st.st_dev, st.st_ino) == (ref.st_dev, ref.st_ino)
class FixtureStat:
    def __init__(self, st):
        self.st = st
        self.st_uid = {'foreign-owner': foreign_uid, 'root-owner': 0}.get(scenario, st.st_uid)
        self.st_gid = foreign_gid if scenario == 'foreign-group' else st.st_gid
    def __getattr__(self, name):
        return getattr(self.st, name)
def stat_overlay(original):
    def wrapped(*args, **kwargs):
        st = original(*args, **kwargs)
        return FixtureStat(st) if is_fixture(st) else st
    return wrapped
real_getxattr = os.getxattr
def getxattr(path, name, **kwargs):
    if scenario.startswith('acl-') and os.fsdecode(name) == 'system.posix_acl_access':
        st = real_fstat(path) if isinstance(path, int) else real_stat(path)
        if is_fixture(st):
            if scenario == 'acl-unreadable':
                raise OSError(errno.EIO, 'fixture ACL read failed')
            if scenario == 'acl-unsupported':
                raise OSError(errno.EOPNOTSUPP, 'fixture ACL read unsupported')
            return b'\\xff\\xff\\xff\\xff'  # unknown ACL encoding version
    return real_getxattr(path, name, **kwargs)
def passwd(name, uid, gid):
    return pwd.struct_passwd((name, 'x', uid, gid, '', '/', '/bin/false'))
with ExitStack() as stack:
    if scenario in ('foreign-owner', 'root-owner', 'foreign-group'):
        for name in ('stat', 'lstat', 'fstat'):
            stack.enter_context(mock.patch.object(os, name, stat_overlay(getattr(os, name))))
    if scenario in ('upg', 'shared-primary', 'shared-supplementary', 'foreign-group'):
        primary = group_gid if scenario in ('shared-primary', 'foreign-group') else foreign_gid
        members = ['other'] if scenario == 'shared-supplementary' else []
        accounts = [passwd('installer', uid, gid), passwd('other', foreign_uid, primary)]
        group = grp.struct_group(('fixture-group', 'x', group_gid, members))
        stack.enter_context(mock.patch.multiple(grp, getgrall=mock.Mock(return_value=[group]),
                                                getgrgid=mock.Mock(return_value=group),
                                                getgrnam=mock.Mock(return_value=group)))
        stack.enter_context(mock.patch.multiple(pwd, getpwall=mock.Mock(return_value=accounts),
                                                getpwuid=mock.Mock(side_effect={p.pw_uid:p for p in accounts}.__getitem__),
                                                getpwnam=mock.Mock(side_effect={p.pw_name:p for p in accounts}.__getitem__)))
    if scenario == 'nss-unavailable':
        def unexpected_lookup(*args):
            raise AssertionError('directory admission must not consult NSS')
        for module, names in ((grp, ('getgrall', 'getgrgid', 'getgrnam')),
                              (pwd, ('getpwall', 'getpwuid', 'getpwnam'))):
            stack.enter_context(mock.patch.multiple(module, **dict.fromkeys(names, unexpected_lookup)))
    if scenario == 'acl-mount-unverified':
        real_open = open
        def open_without_mountinfo(path, *args, **kwargs):
            return io.BytesIO() if path == '/proc/self/mountinfo' else real_open(path, *args, **kwargs)
        stack.enter_context(mock.patch('builtins.open', open_without_mountinfo))
    elif scenario.startswith('acl-'):
        stack.enter_context(mock.patch.object(os, 'getxattr', getxattr))
    sys.argv = [script, 'install', '--user', '--integration-only', '--dry-run',
                '--firefox-dir', directory]
    runpy.run_path(script, run_name='__main__')
"""
        p = self.invoke([sys.executable, "-I", "-c", driver, ROOT / "scripts/host.py",
                         dest, scenario], check=False)
        self.assertEqual(list(dest.iterdir()), [])
        return p

    def assert_group_write_warnings(self, p, directories):
        warnings = [line for line in p.stderr.splitlines() if line.lower().startswith(b"warning:")]
        self.assertEqual(len(warnings), len(directories), p.stderr)
        for path in directories:
            path_field = rb"(?<!\S)/?" + re.escape(os.fsencode(path)) + rb"(?=[: \t)]|$)"
            matches = [line for line in warnings if re.search(path_field, line)]
            self.assertEqual(len(matches), 1, p.stderr)
            self.assertRegex(matches[0], rb"(?i)group.writable")
            self.assertRegex(matches[0], rb"(?i)group members.*(?:modify|replace)")
            self.assertRegex(matches[0], rb"(?i)registrations")
            self.assertRegex(matches[0], rb"(?i)launcher")
            self.assertNotRegex(matches[0], rb"(?i)(?:only member|(?:exclusive|private|single.user) group)")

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

    def test_replace_refuses_group_or_world_writable_conflicting_regular_file(self):
        self.ff.parent.mkdir(parents=True)
        original = b'{"path": "/previous/native-host"}\n'
        self.ff.write_bytes(original)
        backup = self.ff.with_name(self.ff.name + ".openeid-flatpak-backup")
        for mode in (0o664, 0o666):
            self.ff.chmod(mode)
            for args in (("--dry-run",), ()):
                with self.subTest(mode=oct(mode), dry_run=bool(args)):
                    p = self.install("--replace", *args, check=False)
                    self.assertNotEqual(p.returncode, 0, p.stdout)
                    self.assertIn(os.fsencode(self.ff), p.stderr)
                    self.assertRegex(p.stderr, rb"writ(?:e|able)")
                    self.assertEqual(self.ff.read_bytes(), original)
                    self.assertEqual(stat.S_IMODE(self.ff.stat().st_mode), mode)
                    self.assertFalse(backup.exists())
                    self.assertFalse(self.chrome.exists())
        self.ff.chmod(0o600)
        self.install("--replace")
        self.script("uninstall")
        self.assertEqual(self.ff.read_bytes(), original)
        self.assertEqual(stat.S_IMODE(self.ff.stat().st_mode), 0o600)

    def test_restore_refuses_writable_managed_file_or_backup(self):
        self.ff.parent.mkdir(parents=True)
        original = b'{"path": "/previous/native-host"}\n'
        self.ff.write_bytes(original)
        self.ff.chmod(0o600)
        self.install("--replace")
        backup = self.ff.with_name(self.ff.name + ".openeid-flatpak-backup")
        restore_stage = self.ff.with_name(self.ff.name + ".openeid-flatpak-restore")
        launcher = Path(json.loads(self.ff.read_bytes())["path"])
        paths = (self.ff, backup, self.chrome, self.chromium, launcher)
        before = {path: (path.read_bytes(), path.stat().st_ino) for path in paths}
        for path, safe_mode in ((self.ff, 0o644), (backup, 0o600)):
            path.chmod(0o664)
            for args in (("--dry-run",), ()):
                with self.subTest(path=path.name, dry_run=bool(args)):
                    p = self.script("uninstall", *args, check=False)
                    self.assertNotEqual(p.returncode, 0, p.stdout)
                    self.assertIn(os.fsencode(path), p.stderr)
                    self.assertRegex(p.stderr, rb"writ(?:e|able)")
                    self.assertEqual({p: (p.read_bytes(), p.stat().st_ino) for p in paths}, before)
                    self.assertFalse(restore_stage.exists())
            path.chmod(safe_mode)
        self.script("uninstall")
        self.assertEqual(self.ff.read_bytes(), original)
        self.assertFalse(backup.exists())
        self.assertFalse(launcher.exists())

    def test_uninstaller_preserves_modified_registration(self):
        self.install()
        self.chrome.write_text("edited by user")
        self.assertNotEqual(self.script("uninstall", check=False).returncode, 0)
        self.assertEqual(self.chrome.read_text(), "edited by user")

    def test_publication_rejects_mismatched_parent_binding(self):
        target = self.policy_directory("checked-parent", 0o755) / self.ff.name
        unrelated = self.policy_directory("different-parent", 0o755) / self.ff.name
        target.write_bytes(b"fixture registration at checked parent\n")
        unrelated.write_bytes(b"unrelated fixture registration\n")
        before = {p: (p.read_bytes(), p.stat().st_ino) for p in (target, unrelated)}
        # Substitute only what the fresh parent lookup returns. Both paths
        # stay in place; no rename, timing, or real path rebinding is needed.
        driver = """
import contextlib, importlib.util, sys
from pathlib import Path
from unittest import mock
script, name, other = sys.argv[1:]
spec = importlib.util.spec_from_file_location('host_fixture', script)
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)
target, other_parent = Path(name), Path(other)
policy = host.PathPolicy()
original_lookup = host.directory_fd
@contextlib.contextmanager
def different_binding(path, *, policy):
    assert path == target.parent, path
    with original_lookup(other_parent, policy=policy) as found:
        yield found
with original_lookup(target.parent, policy=policy) as checked:
    old = host.file_at(target, checked, policy.uid)
    with mock.patch.object(host, 'directory_fd', different_binding), \\
         mock.patch.object(host, 'check_publication',
                           side_effect=AssertionError('publication must not start')):
        try:
            host.publish(target, b'new fixture payload', 0o644, old, fd=checked, policy=policy)
        except ValueError as exc:
            sys.exit(str(exc))
        raise AssertionError('publication accepted a changed binding')
"""
        p = self.invoke([sys.executable, "-I", "-B", "-c", driver, ROOT / "scripts/host.py",
                         target, unrelated.parent], check=False)
        self.assertEqual(p.returncode, 1)
        self.assertIn(b"registered directory changed", p.stderr)
        self.assertIn(os.fsencode(target.parent), p.stderr)
        self.assertEqual({p: (p.read_bytes(), p.stat().st_ino) for p in before}, before)
        self.assertEqual(list(target.parent.iterdir()), [target])
        self.assertEqual(list(unrelated.parent.iterdir()), [unrelated])

    def test_missing_target_rejects_changed_preflight_ancestor(self):
        ancestor = self.policy_directory("preflight-ancestor", 0o755)
        alternate = self.policy_directory("different-ancestor", 0o755)
        sentinel = alternate / "unrelated-host.json"
        sentinel.write_bytes(b"untouched staged registration\n")
        dest = ancestor / "missing-parent" / "hosts"
        data = ancestor / "missing-data"
        # Model the identity seen after an app command returns, without
        # running Flatpak or actually moving either temporary directory.
        driver = """
import importlib.util, os, sys
from unittest import mock
script, directory, alternate, firefox_dir = sys.argv[1:]
spec = importlib.util.spec_from_file_location('host_fixture', script)
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)
expected = os.stat(directory)
different = os.stat(alternate)
real_fstat = os.fstat
after_apps = False
def install_apps(*a, **kw):
    global after_apps
    after_apps = True
    print('fixture app command returned', flush=True)
def stat_after_apps(fd):
    current = real_fstat(fd)
    if after_apps and os.path.samestat(current, expected):
        return different
    return current
sys.argv = [script, 'install', '--user', '--firefox-dir', firefox_dir]
with mock.patch.object(host, 'install_apps', install_apps), \\
     mock.patch.object(os, 'fstat', stat_after_apps):
    try:
        sys.exit(host.main())
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))
"""
        with mock.patch.dict(self.env, {"XDG_DATA_HOME": str(data)}):
            p = self.invoke([sys.executable, "-I", "-B", "-c", driver, ROOT / "scripts/host.py",
                             ancestor, alternate, dest], check=False)
        self.assertIn(b"fixture app command returned", p.stdout)
        self.assertEqual(p.returncode, 1)
        self.assertIn(b"planned directory changed", p.stderr)
        self.assertIn(os.fsencode(ancestor), p.stderr)
        self.assertEqual(list(ancestor.iterdir()), [])
        self.assertEqual(list(alternate.iterdir()), [sentinel])
        self.assertEqual(sentinel.read_bytes(), b"untouched staged registration\n")
        self.assertFalse(dest.parent.exists())

    def test_custom_browser_directory(self):
        dest = self.home / 'custom "browser"/hosts'
        self.install("--firefox-dir", dest)
        self.assertFalse(self.ff.exists())
        self.assertEqual(json.loads((dest / self.ff.name).read_text())["allowed_extensions"],
                         [FIREFOX_ID])
        self.script("uninstall")
        self.assertFalse((dest / self.ff.name).exists())

    def test_owner_only_write_in_755_and_700_browser_directories(self):
        public = self.policy_directory("public-read", 0o755)
        private = self.policy_directory("private", 0o700)
        self.install("--firefox-dir", public, "--extra-chromium-dir", private)
        paths = [d / self.ff.name for d in (public, private)]
        for path in paths:
            self.assertTrue(path.is_file())
        self.script("uninstall")
        for path in paths:
            self.assertFalse(path.exists())

    def test_unsafe_ancestor_rejected_even_with_private_child(self):
        ancestor = self.policy_directory("world-writable-ancestor", 0o777)
        child = ancestor / "private-child"
        child.mkdir(mode=0o700)
        self.assert_rejected_directory(child, ancestor, diagnostic=rb"world.writable")

    def test_private_ancestor_does_not_authorize_later_acl_write_grant(self):
        if os.geteuid() == 0:
            self.skipTest("access ACL exception is for non-root user scope")
        dest = self.home / "later-acl-write"
        dest.mkdir()
        self.set_acl(dest, group=5, mask=7, named_group=(os.getegid(), 7), expected_mode=0o775)
        self.assert_rejected_directory(dest, diagnostic=rb"ACL grants write")

    def test_sticky_ancestor_permits_existing_owned_child(self):
        sticky = self.policy_directory("sticky", 0o1777)
        owned = sticky / "owned"
        owned.mkdir(mode=0o700)
        self.assertEqual(owned.stat().st_uid, os.geteuid())
        # A missing leaf is safe below the existing protected child, not
        # directly below the sticky directory.
        dest = owned / "new-hosts"
        self.install("--firefox-dir", dest, "--dry-run")
        self.assertFalse(dest.exists())
        self.install("--firefox-dir", dest)
        self.assertTrue((dest / self.ff.name).is_file())
        self.script("uninstall")
        self.assertFalse((dest / self.ff.name).exists())

    def test_sticky_directory_is_not_an_install_destination(self):
        sticky = self.policy_directory("sticky", 0o1777)
        self.assert_rejected_directory(sticky)
        missing = sticky / "not-created-directly-under-sticky"
        self.assert_rejected_directory(missing, sticky)
        self.assertFalse(missing.exists())

    def test_symlink_to_safe_browser_directory_is_rejected(self):
        safe = self.policy_directory("safe", 0o755)
        link = safe.with_name("browser-link")
        link.symlink_to(safe, target_is_directory=True)
        self.assert_rejected_directory(link)
        self.assertTrue(link.is_symlink())
        self.assertEqual(list(safe.iterdir()), [])

    def test_foreign_owner_is_rejected(self):
        for mode in (0o755, 0o775):
            with self.subTest(mode=oct(mode)):
                dest = self.policy_directory(f"foreign-owner-{mode:o}", mode)
                p = self.directory_policy_probe(dest, "foreign-owner")
                self.assertNotEqual(p.returncode, 0, p.stdout)
                self.assertIn(os.fsencode(dest), p.stderr)
                self.assertRegex(p.stderr, rb"unsafe directory owner")

    def test_root_owned_plain_775_is_rejected_in_user_scope(self):
        dest = self.policy_directory("root-owned-775", 0o775)
        p = self.directory_policy_probe(dest, "root-owner")
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertIn(os.fsencode(dest), p.stderr)
        self.assertRegex(p.stderr, rb"group.writable")

    def test_plain_group_write_warns_without_relying_on_nss_membership(self):
        if os.geteuid() == 0:
            self.skipTest("plain group write exception is for non-root user scope")
        dest = self.policy_directory("plain-775", 0o775)
        self.assertNotIn("system.posix_acl_access", os.listxattr(dest))
        warnings = self.install("--firefox-dir", dest, "--dry-run").stderr
        for scenario in ("upg", "shared-primary", "shared-supplementary", "foreign-group",
                         "nss-unavailable"):
            with self.subTest(scenario=scenario):
                p = self.directory_policy_probe(dest, scenario)
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assert_group_write_warnings(p, (dest,))
                if scenario != "foreign-group":  # this fixture changes the reported GID
                    self.assertEqual(p.stderr, warnings)

    def test_exact_775_acl_mask_is_not_itself_a_write_grant(self):
        if os.geteuid() == 0:
            self.skipTest("access ACL exception is for non-root user scope")
        dest = self.policy_directory("acl-read-only-group", 0o755)
        self.set_acl(dest, group=5, mask=7, expected_mode=0o775)
        manifest = dest / self.ff.name
        old = b'{"path": "/previous/native-host"}\n'
        manifest.write_bytes(old)
        original_inode = manifest.stat().st_ino
        install_args = ("--firefox-dir", dest, "--replace")
        self.install(*install_args, "--dry-run")
        self.assertEqual(manifest.read_bytes(), old)
        self.assertEqual(list(dest.iterdir()), [manifest])
        self.install(*install_args)
        self.assertEqual(json.loads(manifest.read_bytes())["allowed_extensions"], [FIREFOX_ID])
        self.install("--firefox-dir", dest)
        self.script("uninstall", "--dry-run")
        self.assertNotEqual(manifest.read_bytes(), old)
        self.script("uninstall")
        self.assertEqual(manifest.read_bytes(), old)
        self.assertEqual(manifest.stat().st_ino, original_inode)
        self.assertEqual(list(dest.iterdir()), [manifest])
        self.assertEqual(stat.S_IMODE(dest.stat().st_mode), 0o775)

    def test_exact_775_acl_with_effective_untrusted_write_is_rejected(self):
        if os.geteuid() == 0:
            self.skipTest("access ACL exception is for non-root user scope")
        foreign_uid = next(uid for uid in (65534, 65533) if uid != os.geteuid())
        writers = {"owning-group": {"group": 7},
                   "named-user": {"group": 5, "named_user": (foreign_uid, 7)},
                   "named-group": {"group": 5, "named_group": (os.getegid(), 7)}}
        for writer, acl in writers.items():
            with self.subTest(writer=writer):
                dest = self.policy_directory(f"acl-write-{writer}", 0o755)
                self.set_acl(dest, mask=7, expected_mode=0o775, **acl)
                self.assert_rejected_directory(dest, diagnostic=rb"ACL grants write")

    def test_exact_775_acl_rejects_named_writers_even_for_root_and_current_uid(self):
        if os.geteuid() == 0:
            self.skipTest("access ACL exception is for non-root user scope")
        for uid in (0, os.geteuid()):
            with self.subTest(uid=uid):
                dest = self.policy_directory(f"acl-trusted-{uid}", 0o755)
                self.set_acl(dest, group=5, mask=7, named_user=(uid, 7), expected_mode=0o775)
                self.assert_rejected_directory(dest, diagnostic=rb"ACL grants write")

    def test_default_layout_accepts_real_775_acls_without_changing_them(self):
        if os.geteuid() == 0:
            self.skipTest("access ACL exception is for non-root user scope")
        local = self.home / ".local"
        share, state = local / "share", local / "state"
        dirs = (local, share, state)
        for path in dirs:
            path.mkdir()
            self.set_acl(path, group=5, mask=7, expected_mode=0o775)

        def metadata():
            return {p: (stat.S_IMODE(p.stat().st_mode), os.getxattr(p, "system.posix_acl_access"))
                    for p in dirs}

        before = metadata()
        launcher = share / "openeid-flatpak/web-eid"
        inventory = state / "openeid-flatpak/inventory.json"
        with mock.patch.dict(self.env):
            del self.env["XDG_DATA_HOME"], self.env["XDG_STATE_HOME"]
            self.assert_group_write_warnings(self.install("--dry-run"), ())
            self.assertEqual(list(share.iterdir()), [])
            self.assertEqual(list(state.iterdir()), [])
            self.assertFalse(self.ff.exists())
            self.assertEqual(metadata(), before)
            self.assert_group_write_warnings(self.install(), ())
            self.assertEqual(Path(json.loads(self.ff.read_bytes())["path"]), launcher)
            self.assertTrue(launcher.is_file())
            self.assertTrue(inventory.is_file())
            self.assertEqual(metadata(), before)
            self.script("uninstall")
        self.assertTrue(all(not p.exists() for p in (launcher, inventory, self.ff)))
        self.assertEqual(metadata(), before)

    def test_default_layout_accepts_plain_775_directories_with_deduplicated_warnings(self):
        if os.geteuid() == 0:
            self.skipTest("plain group write exception is for non-root user scope")
        local = self.home / ".local"
        share, state = local / "share", local / "state"
        dirs = (local, share, state, self.home / ".mozilla", self.home / ".config")
        for path in dirs:
            path.mkdir()
            path.chmod(0o775)
            for attr in ("system.posix_acl_access", "system.posix_acl_default"):
                with self.assertRaises(OSError) as exc:
                    os.getxattr(path, attr)
                if exc.exception.errno in (errno.ENOSYS, errno.EOPNOTSUPP):
                    self.skipTest(f"{attr} unsupported on fixture filesystem: {exc.exception}")
                self.assertEqual(exc.exception.errno, errno.ENODATA)
            self.assertEqual(path.stat().st_uid, os.geteuid())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o775)

        def metadata():
            return {p: (p.stat().st_mode, p.stat().st_ino,
                        tuple(sorted(a for a in os.listxattr(p) if a.startswith("system.posix_acl_"))))
                    for p in dirs}

        def installed_files():
            return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in files}

        before = metadata()
        launcher = share / "openeid-flatpak/web-eid"
        inventory = state / "openeid-flatpak/inventory.json"
        files = (launcher, inventory, self.ff, self.chrome, self.chromium)
        with mock.patch.dict(self.env):
            del self.env["XDG_DATA_HOME"], self.env["XDG_STATE_HOME"], self.env["XDG_CONFIG_HOME"]
            for scope in (("--user",), ()):
                p = self.invoke([ROOT / "scripts/install.sh", *scope,
                                 "--integration-only", "--dry-run"])
                self.assert_group_write_warnings(p, dirs)
                self.assertEqual(set(self.home.rglob("*")), set(dirs))
                self.assertEqual(metadata(), before)

            p = self.install()
            self.assert_group_write_warnings(p, dirs)
            for manifest in (self.ff, self.chrome, self.chromium):
                self.assertEqual(Path(json.loads(manifest.read_bytes())["path"]), launcher)
            installed = installed_files()
            self.assertEqual(metadata(), before)

            self.fake("pcsc_scan", """test "$1" = -r && printf '0: Fixture reader\\n'""")
            with socket.socket(socket.AF_UNIX) as sock:
                sock.bind(self.env["PCSCLITE_CSOCK_NAME"])
                p = self.script("doctor", check=False)
            # Doctor checks the launcher and browser manifests, not inventory.
            self.assert_group_write_warnings(p, tuple(path for path in dirs if path != state))
            errors = [line for line in p.stderr.splitlines() if line.startswith(b"CHECK:")]
            if os.access("/usr/bin/flatpak", os.X_OK):
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertIn(b"local checks passed", p.stdout)
                self.assertEqual(errors, [])
            else:
                # Offline fixtures also run on hosts without the absolute path
                # that the real launcher (but not the fixture) requires.
                self.assertEqual(p.returncode, 1, p.stderr)
                self.assertEqual(errors, [b"CHECK: launcher requires executable /usr/bin/flatpak"])
            self.assertEqual(installed_files(), installed)
            self.assertEqual(metadata(), before)

            p = self.script("uninstall", "--dry-run")
            self.assert_group_write_warnings(p, dirs)
            self.assertEqual(installed_files(), installed)
            self.assertEqual(metadata(), before)
            p = self.script("uninstall")
            self.assert_group_write_warnings(p, dirs)
        self.assertTrue(all(not p.exists() for p in files))
        self.assertEqual(metadata(), before)

    def test_group_write_warning_deduplicates_leading_slash_aliases(self):
        if os.geteuid() == 0:
            self.skipTest("plain group write exception is for non-root user scope")
        local = self.home / ".local"
        local.mkdir()
        local.chmod(0o775)
        # State and launcher traverse the same .local via different spellings.
        with mock.patch.dict(self.env, {"XDG_STATE_HOME": "/" + str(local / "state")}):
            p = self.install("--dry-run")
        self.assert_group_write_warnings(p, (local,))
        self.assertIn(os.fsencode(local / "share/openeid-flatpak/web-eid"), p.stdout)
        self.assertEqual(list(local.iterdir()), [])

    def test_unreadable_unsupported_or_unrecognized_acl_is_not_authorization(self):
        if os.geteuid() == 0:
            self.skipTest("access ACL exception is for non-root user scope")
        dest = self.policy_directory("acl-unknown", 0o755)
        self.set_acl(dest, group=5, mask=7, expected_mode=0o775)
        diagnostics = {"acl-unreadable": b"fixture ACL read failed",
                       "acl-unsupported": b"fixture ACL read unsupported",
                       "acl-malformed": b"invalid POSIX ACL encoding",
                       "acl-mount-unverified": b"filesystem not verified for POSIX ACLs"}
        for scenario, diagnostic in diagnostics.items():
            with self.subTest(scenario=scenario):
                p = self.directory_policy_probe(dest, scenario)
                self.assertNotEqual(p.returncode, 0, p.stdout)
                self.assertIn(os.fsencode(dest), p.stderr)
                self.assertIn(diagnostic, p.stderr)

    def test_default_acl_is_checked_before_directory_creation(self):
        ancestor = self.policy_directory("inheritable-acl", 0o755)
        existing = ancestor / "already-owned"
        existing.mkdir(mode=0o700)
        self.set_acl(ancestor, group=7, mask=7, default=True, expected_mode=0o755)
        self.install("--firefox-dir", existing)
        self.assertTrue((existing / self.ff.name).is_file())
        self.script("uninstall")
        missing = ancestor / "would-inherit"
        self.assert_rejected_directory(missing, ancestor, diagnostic=rb"default POSIX ACL")
        self.assertFalse(missing.exists())

    def test_plain_775_does_not_authorize_unsafe_default_acl(self):
        if os.geteuid() == 0:
            self.skipTest("plain group write exception is for non-root user scope")
        ancestor = self.policy_directory("plain-775-inheritable-acl", 0o775)
        self.set_acl(ancestor, group=7, mask=7, default=True, expected_mode=0o775)
        self.assertNotIn("system.posix_acl_access", os.listxattr(ancestor))
        missing = ancestor / "would-inherit"
        self.assert_rejected_directory(missing, ancestor, diagnostic=rb"default POSIX ACL")
        self.assertFalse(missing.exists())

    def test_default_acl_mask_can_rule_out_an_inherited_write_grant(self):
        ancestor = self.policy_directory("masked-default-acl", 0o755)
        self.set_acl(ancestor, group=7, mask=5, default=True, expected_mode=0o755)
        dest = ancestor / "new-host-directory"
        self.install("--firefox-dir", dest, "--dry-run", umask=0o002)
        self.assertFalse(dest.exists())
        self.install("--firefox-dir", dest, umask=0o002)
        self.assertEqual(stat.S_IMODE(dest.stat().st_mode), 0o755)
        self.assertTrue((dest / self.ff.name).is_file())
        self.script("uninstall")
        self.assertFalse((dest / self.ff.name).exists())

    def test_default_acl_must_allow_owner_use_before_app_or_host_changes(self):
        # DigiDoc4 is missing in the fake installation, so success would
        # reach an app-install plan (dry run) or this no-op mutation logger.
        self.fake("flatpak", """
case "$1" in
    info) test "$3" != ee.ria.qdigidoc4 ;;
    *) printf '%s\\n' "$*" >> "$HOME/flatpak-mutations"; exit 91 ;;
esac
""")
        for owner in (5, 6):
            ancestor = self.policy_directory(f"unusable-owner-{owner}", 0o755)
            self.set_acl(ancestor, group=5, mask=5, owner=owner, default=True, expected_mode=0o755)
            missing = ancestor / "new-host-directory"
            for args in (("--dry-run",), ()):
                with self.subTest(owner=owner, dry_run=bool(args)):
                    p = self.script("install", "--firefox-dir", missing, *args, check=False)
                    self.assertNotEqual(p.returncode, 0, p.stdout)
                    self.assertIn(os.fsencode(missing), p.stderr)
                    self.assertRegex(p.stderr, rb"default POSIX ACL.*owner")
                    self.assertNotIn(b"flatpak install", p.stdout)
                    self.assertFalse((self.home / "flatpak-mutations").exists())
                    self.assertFalse(missing.exists())
                    self.assertFalse(self.chrome.exists())
                    self.assertFalse(self.chromium.exists())
                    self.assertFalse((Path(self.env["XDG_DATA_HOME"]) /
                                      "openeid-flatpak/web-eid").exists())

    def test_unchanged_reinstall_does_not_require_safe_default_acl(self):
        if os.geteuid() == 0:
            self.skipTest("access ACL exception is for non-root user scope")
        dest = self.policy_directory("unchanged-with-inheritable-acl", 0o755)
        self.set_acl(dest, group=5, mask=7, expected_mode=0o775)
        self.install("--firefox-dir", dest)
        manifest = dest / self.ff.name
        self.set_acl(dest, group=7, mask=7, default=True, expected_mode=0o775)

        def snapshot():
            st = manifest.stat()
            return (manifest.read_bytes(), st.st_ino, st.st_mtime_ns,
                    os.getxattr(dest, "system.posix_acl_access"),
                    os.getxattr(dest, "system.posix_acl_default"))

        before = snapshot()
        for args in (("--dry-run",), ()):
            with self.subTest(dry_run=bool(args)):
                p = self.install("--firefox-dir", dest, *args)
                self.assertIn(b"unchanged: " + os.fsencode(manifest), p.stdout)
                self.assertEqual(snapshot(), before)

    def test_doctor_and_uninstall_report_unsafe_existing_host_directory(self):
        dest = self.policy_directory("directory-permission-change", 0o755)
        self.install("--firefox-dir", dest)
        manifest = dest / self.ff.name
        launcher = Path(json.loads(manifest.read_bytes())["path"])
        inventory = Path(self.env["XDG_STATE_HOME"]) / "openeid-flatpak/inventory.json"
        paths = (manifest, self.chromium, self.chrome, launcher, inventory)
        before = {path: path.read_bytes() for path in paths}
        dest.chmod(0o777)
        p = self.script("doctor", "--firefox-dir", dest, check=False)
        self.assertNotEqual(p.returncode, 0, p.stdout)
        details = [line for line in p.stderr.splitlines() if os.fsencode(dest) in line]
        self.assertTrue(any(b"world-writable" in line for line in details), p.stderr)
        for args in (("--dry-run",), ()):
            with self.subTest(dry_run=bool(args)):
                p = self.script("uninstall", *args, check=False)
                self.assertNotEqual(p.returncode, 0, p.stdout)
                self.assertIn(os.fsencode(dest), p.stderr)
                self.assertEqual({path: path.read_bytes() for path in paths}, before)
        dest.chmod(0o755)
        self.script("uninstall")
        self.assertTrue(all(not path.exists() for path in paths))

    def test_user_new_directories_with_common_umasks(self):
        for umask in (0o002, 0o022):
            with self.subTest(umask=oct(umask)):
                base = self.policy_directory(f"user-umask-{umask:o}", 0o755)
                dest = base / "mozilla/native-messaging-hosts"
                data = base / "share"
                state = base / "state"
                env = {"XDG_DATA_HOME": str(data), "XDG_STATE_HOME": str(state)}
                with mock.patch.dict(self.env, env):
                    self.install("--firefox-dir", dest, "--dry-run", umask=umask)
                    self.assertEqual(list(base.iterdir()), [])
                    self.install("--firefox-dir", dest, umask=umask)
                    self.assertEqual(stat.S_IMODE(dest.stat().st_mode), 0o755)
                    manifest = dest / self.ff.name
                    launcher = Path(json.loads(manifest.read_bytes())["path"])
                    self.assertEqual(stat.S_IMODE(launcher.parent.stat().st_mode), 0o755)
                    self.assertEqual(stat.S_IMODE((state / "openeid-flatpak").stat().st_mode), 0o700)
                    self.script("uninstall", umask=umask)
                    self.assertFalse(manifest.exists())
                    self.assertFalse(launcher.exists())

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
    target = os.fsdecode(dst)
    if not os.path.isabs(target) and kw.get('dst_dir_fd') is not None:
        target = os.path.join(os.readlink(f"/proc/self/fd/{kw['dst_dir_fd']}"), target)
    if os.path.normpath(target) == dest:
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

    def staged_system_install(self, *args, umask=0o077, check=True):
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
sys.argv = [sys.argv[1], 'install', '--system', '--integration-only', *sys.argv[2:]]
with mock.patch.object(host, 'Layout', stage), mock.patch.object(os, 'geteuid', side_effect=uids()):
    try:
        sys.exit(host.main())
    except (OSError, ValueError) as error:
        sys.exit(f'openeid-flatpak: {error}')
"""
        return self.invoke([sys.executable, "-I", "-c", driver, ROOT / "scripts/host.py", *args],
                           check=check, umask=umask)

    def test_system_mode_staged_directory_permissions(self):
        self.staged_system_install()
        self.assertEqual(self.ff.parent.stat().st_mode & 0o777, 0o755)
        launcher = Path(json.loads(self.ff.read_text())["path"])
        self.assertEqual(launcher.parent.stat().st_mode & 0o777, 0o755)
        inventory = self.home / ".local/state/openeid-flatpak"
        self.assertEqual(inventory.stat().st_mode & 0o777, 0o700)

    def test_system_scope_uses_secure_modes_under_common_umasks(self):
        for umask in (0o002, 0o022):
            with self.subTest(umask=oct(umask)):
                base = self.policy_directory(f"system-umask-{umask:o}", 0o755)
                env = {"HOME": str(base), "XDG_DATA_HOME": str(base / "share"),
                       "XDG_CONFIG_HOME": str(base / "config"), "XDG_STATE_HOME": str(base / "state")}
                with mock.patch.dict(self.env, env):
                    self.staged_system_install(umask=umask)
                manifest = base / self.ff.relative_to(self.home)
                launcher = Path(json.loads(manifest.read_bytes())["path"])
                self.assertEqual(stat.S_IMODE(manifest.parent.stat().st_mode), 0o755)
                self.assertEqual(stat.S_IMODE(launcher.parent.stat().st_mode), 0o755)
                self.assertEqual(stat.S_IMODE((base / "state/openeid-flatpak").stat().st_mode), 0o700)

    def test_system_scope_disallows_group_write_even_with_safe_user_acl(self):
        dest = self.policy_directory("system-with-access-acl", 0o755)
        self.set_acl(dest, group=5, mask=7, expected_mode=0o775)
        p = self.staged_system_install("--firefox-dir", dest, check=False)
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertIn(os.fsencode(dest), p.stderr)
        self.assertRegex(p.stderr, rb"group.writable")
        self.assertEqual(list(dest.iterdir()), [])

    def test_system_scope_disallows_plain_775(self):
        dest = self.policy_directory("system-without-access-acl", 0o775)
        p = self.staged_system_install("--firefox-dir", dest, check=False)
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertIn(os.fsencode(dest), p.stderr)
        self.assertRegex(p.stderr, rb"group.writable")
        self.assertEqual(list(dest.iterdir()), [])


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
