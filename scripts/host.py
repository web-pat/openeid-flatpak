"""Host-only integration. Do not copy this installer into either sandbox."""

import argparse
import contextlib
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile

ASSETS = Path(__file__).resolve().parents[1] / "integration"
APP = "eu.webeid.WebEid"
DIGI = "ee.ria.qdigidoc4"
RUNTIME = "org.kde.Platform//6.11"
APP_REF = f"app/{APP}/x86_64/stable"
DIGI_REF = f"app/{DIGI}/x86_64/stable"
MANIFEST = "eu.webeid.json"
LIMIT = 1024 * 1024


def arguments(action):
    p = argparse.ArgumentParser(prog=f"scripts/{action}.sh", description={
        "install": "Install/reuse DigiDoc4 from configured Flathub and a trusted local "
                   "Web eID bundle (or reuse an installed Web eID), then explicitly register "
                   "host integration for native browsers. This installer does not explicitly add remotes "
                   "or install browser extensions. During bundle installation, Flatpak may create a "
                   "bundle origin and configure the advertised runtime remote.",
        "uninstall": "Use the saved inventory to remove unchanged project files and restore "
                     "backups. Modified files and backups are preserved for manual review.",
        "doctor": "Read-only native browser, registration, Flatpak and smart-card diagnostics. "
                  "Never requests a PIN. Exit nonzero for failed or unavailable checks.",
    }[action])
    scope = p.add_mutually_exclusive_group()
    scope.add_argument("--user", action="store_true", help="user scope (default; do not use sudo)")
    scope.add_argument("--system", action="store_true", help="system scope; changes require root; use only "
                       "a trusted checkout and bundle that unprivileged accounts cannot modify")
    if action != "doctor":
        p.add_argument("--dry-run", action="store_true", help="show the plan; do not change files or apps")
    if action == "install":
        mode = p.add_mutually_exclusive_group()
        mode.add_argument("--integration-only", action="store_true",
                          help="register host files only; skip Flatpak operations and checks")
        mode.add_argument("--bundle", type=Path, help="trusted local Web eID .flatpak; libflatpak.so.0 "
                          "validates the x86_64/stable app ref before any installation; used if app absent")
        p.add_argument("--web-eid-only", action="store_true", help="skip the separate DigiDoc4 installation")
        p.add_argument("--replace", action="store_true",
                       help="back up conflicting regular browser registrations before replacement; "
                            "never overwrite an unowned launcher or a modified project file")
    if action == "uninstall":
        p.add_argument("--remove-apps", action="store_true", help="also uninstall apps first installed "
                       "by this workflow if ref, origin and commit still match; retain changed or "
                       "ambiguous deployments, app data and runtimes")
    else:
        for name in ("firefox", "chrome", "chromium"):
            group = p.add_mutually_exclusive_group()
            group.add_argument(f"--{name}-dir", type=Path, metavar="ABS_DIR",
                           help=f"override {name} host manifest directory, NOT the profile")
            if name != "firefox":
                group.add_argument(f"--{name}-user-data-dir", type=Path, metavar="ABS_DIR",
                                   help=f"{name} custom user-data root (adds NativeMessagingHosts)")
        p.add_argument("--extra-chromium-dir", type=Path, action="append", default=[], metavar="ABS_DIR",
                       help="additional Chromium-family host manifest directory (repeatable)")
    return p.parse_args(sys.argv[2:])


def absolute(p):
    if not p.is_absolute() or ".." in p.parts:
        raise ValueError(f"absolute path without '..' required: {p}")
    return p


def envdir(key, default):
    return absolute(Path(os.environ.get(key) or default))


class Layout:
    def __init__(self, a):
        if a.system:
            data = Path("/usr/local/libexec")
            state = Path("/var/lib")
            lib = "lib64" if not Path("/etc/debian_version").exists() and Path("/usr/lib64").exists() else "lib"
            directories = [Path("/usr") / lib / "mozilla/native-messaging-hosts",
                           Path("/etc/opt/chrome/native-messaging-hosts"),
                           Path("/etc/chromium/native-messaging-hosts")]
        else:
            home = absolute(Path.home())
            config = envdir("CHROME_CONFIG_HOME", envdir("XDG_CONFIG_HOME", home / ".config"))
            data = envdir("XDG_DATA_HOME", home / ".local/share")
            state = envdir("XDG_STATE_HOME", home / ".local/state")
            directories = [home / ".mozilla/native-messaging-hosts",
                           config / "google-chrome/NativeMessagingHosts",
                           config / "chromium/NativeMessagingHosts"]
        self.state = state / "openeid-flatpak"
        self.launcher = data / "openeid-flatpak/web-eid"
        self.files = {self.launcher: ((ASSETS / "launcher/web-eid").read_bytes(), 0o755)}
        if not hasattr(a, "firefox_dir"):
            return
        ff, chrome, chromium = directories
        if a.chrome_user_data_dir:
            chrome = absolute(a.chrome_user_data_dir) / "NativeMessagingHosts"
        if a.chromium_user_data_dir:
            chromium = absolute(a.chromium_user_data_dir) / "NativeMessagingHosts"
        for directory, template in [(a.firefox_dir or ff, "eu.webeid.firefox.json.cmake"),
                                    (a.chrome_dir or chrome, "eu.webeid.json.cmake"),
                                    (a.chromium_dir or chromium, "eu.webeid.json.cmake"),
                                    *((d, "eu.webeid.json.cmake") for d in a.extra_chromium_dir)]:
            dest = absolute(directory) / MANIFEST
            text = (ASSETS / "native-messaging" / template).read_text()
            payload = (text.replace('"@WEBEID_PATH@"', json.dumps(str(self.launcher))).encode(), 0o644)
            if dest in self.files and self.files[dest] != payload:
                raise ValueError(f"incompatible browser directories: {dest}")
            self.files[dest] = payload


def sync_directory(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def check_dirs(directory, create=False, mode=0o755):
    """Reject symlinks, non-directories and untrusted owners along the path."""
    private = False
    for d in [*reversed(directory.parents), directory]:
        try:
            s = d.lstat()
        except FileNotFoundError:
            if create:
                d.mkdir(mode=mode)
                sync_directory(d.parent)
                private |= not (mode & 0o011)
            continue
        if not stat.S_ISDIR(s.st_mode) or s.st_uid not in (0, os.geteuid()):
            raise ValueError(f"unsafe directory: {d}")
        if not private and s.st_mode & 0o002 and not s.st_mode & stat.S_ISVTX:
            raise ValueError(f"world-writable directory: {d}")
        if not private and s.st_mode & 0o020 and not s.st_mode & stat.S_ISVTX:
            raise ValueError(f"group-writable directory: {d}; use a private installation path")
        private |= not (s.st_mode & 0o011)


def fingerprint(data, mode):
    return [hashlib.sha256(data).hexdigest(), stat.S_IMODE(mode)]


def inspect(p, owner=None):
    """Never adopt symlinks, devices, foreign uid files or oversized inputs."""
    check_dirs(p.parent)
    try:
        s = p.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(s.st_mode) or s.st_uid != (os.geteuid() if owner is None else owner) or s.st_size > LIMIT:
        raise ValueError(f"unsafe or foreign file: {p}")
    return fingerprint(p.read_bytes(), s.st_mode)


def publish(p, data, mode, old):
    check_dirs(p.parent, create=True)
    with tempfile.NamedTemporaryFile(dir=p.parent, prefix=".openeid-", delete=False) as out:
        tmp = Path(out.name)
        try:
            out.write(data)
            out.flush()
            os.fchmod(out.fileno(), mode)
            os.fsync(out.fileno())
            if inspect(p) != old:
                raise ValueError(f"destination changed during installation: {p}")
            if old is None:
                os.link(tmp, p)  # O_EXCL semantics for new registrations
            else:
                os.replace(tmp, p)
        finally:
            tmp.unlink(missing_ok=True)
        sync_directory(p.parent)


class Inventory:
    def __init__(self, layout):
        self.path = layout.state / "inventory.json"
        self.old = inspect(self.path)
        if self.old and self.old[1] != 0o600:
            raise ValueError(f"unsafe inventory permissions: {self.path}")
        self.data = json.loads(self.path.read_bytes()) if self.old else {"version": 1, "files": {}, "apps": []}
        if self.data["version"] != 1:
            raise ValueError("unrecognized inventory version")
        self.files = self.data["files"]
        self.apps = self.data["apps"]

    def save(self):
        data = (json.dumps(self.data, indent=2, sort_keys=True) + "\n").encode()
        publish(self.path, data, 0o600, self.old)
        self.old = fingerprint(data, 0o600)


@contextlib.contextmanager
def locked(directory, write, system=False):
    if system:
        # If an administrator is bootstrapping a fresh root, only our own leaf
        # inventory directory should be private, never its /var/lib ancestor.
        check_dirs(directory.parent, create=write, mode=0o755)
    check_dirs(directory, create=write, mode=0o700)
    if not directory.exists():
        yield
        return
    s = directory.stat()
    if s.st_uid != os.geteuid() or s.st_mode & 0o077:
        raise ValueError(f"expected private inventory directory (0700): {directory}")
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        yield
    finally:
        os.close(fd)


def backup(p):
    return p.with_name(p.name + ".openeid-flatpak-backup")


def plan_files(a, layout, inv):
    todo = []
    owner = 0 if a.system else os.geteuid()
    for p, (data, mode) in layout.files.items():
        current = inspect(p, owner)
        record = inv.files.get(str(p))
        target = fingerprint(data, mode)
        if record:
            phase = record.get("pending")
            if phase not in (None, "install"):
                raise ValueError(f"uninstall interrupted; rerun uninstall before installing: {p}")
            if record["original"]:
                saved = inspect(backup(p), owner)
                if saved != record["original"] and not (
                        saved is None and phase == "install" and record.get("first_backup")
                        and current == record["original"]):
                    raise ValueError(f"backup missing or changed: {backup(p)}")
            if current == target == record["installed"] and phase is None:
                print("unchanged:", p)
                continue
            if current is not None and current != record["installed"]:
                if phase != "install" or current != record["previous"]:
                    raise ValueError(f"modified project file (not replacing): {p}")
        elif current is not None:
            print("conflicting registration or launcher:", p, file=sys.stderr)
            if not a.replace or p == layout.launcher:
                raise ValueError("not overwriting; inspect registration and use --replace to back it up")
            if inspect(backup(p), owner) is not None:
                raise ValueError(f"backup already exists: {backup(p)}")
        todo.append((p, current, record, target))
    return todo


def flatpak(a):
    binary = "/usr/bin/flatpak" if a.system else shutil.which("flatpak")
    if not binary or not os.access(binary, os.X_OK):
        raise ValueError("Flatpak not available; install flatpak on the host")
    return [binary]


def validate_bundle(path):
    """Use libflatpak's own FlatpakBundleRef parser; never unpack or run the app."""
    ptr, string = ctypes.c_void_p, ctypes.c_char_p
    try:
        gio = ctypes.CDLL("libgio-2.0.so.0")
        fp = ctypes.CDLL("libflatpak.so.0")
        def bind(lib, symbol, result, *args):
            function = getattr(lib, symbol)
            function.restype, function.argtypes = result, args
            return function
        file_new = bind(gio, "g_file_new_for_path", ptr, string)
        release = bind(gio, "g_object_unref", None, ptr)
        parse = bind(fp, "flatpak_bundle_ref_new", ptr, ptr, ptr)
        ref_string = bind(fp, "flatpak_ref_format_ref_cached", string, ptr)
        arch = bind(fp, "flatpak_get_default_arch", string)
    except (OSError, AttributeError) as err:
        raise ValueError("bundle validation requires the system libflatpak.so.0 and GLib") from err
    if arch() != b"x86_64":
        raise ValueError("only x86_64 is supported")
    file = file_new(os.fsencode(path))
    try:
        ref = parse(file, None)
        if not ref:
            raise ValueError("invalid Flatpak bundle")
        try:
            if ref_string(ref) != APP_REF.encode():
                raise ValueError(f"wrong bundle ref (expected {APP_REF})")
        finally:
            release(ref)
    finally:
        release(file)


@contextlib.contextmanager
def verified_input(a):
    if not getattr(a, "bundle", None):
        yield
        return
    # Use the same private snapshot for both validation and installation.
    # Replacing the supplied pathname between the two cannot change the input.
    with tempfile.TemporaryDirectory(prefix="openeid-bundle-") as tmp:
        file = Path(tmp) / "web-eid.flatpak"
        fd = os.open(a.bundle, os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as src:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("local bundle must be a regular file")
            with file.open("xb") as dst:
                shutil.copyfileobj(src, dst)
        # libflatpak/GLib may initialize a user cache even for a metadata read.
        cache = os.environ.get("XDG_CACHE_HOME")
        try:
            os.environ["XDG_CACHE_HOME"] = tmp
            validate_bundle(file)
        finally:
            if cache is None:
                del os.environ["XDG_CACHE_HOME"]
            else:
                os.environ["XDG_CACHE_HOME"] = cache
        print(f"verified {a.bundle}: {APP_REF}")
        a.bundle = file
        yield


def query(binary, scope, ref, *options):
    # Even `flatpak info` initializes absent repositories and creates a cache.
    # Redirect both scratch data and any absent installation into a temporary
    # directory, particularly for doctor and dry runs on a fresh machine.
    with tempfile.TemporaryDirectory(prefix="openeid-info-") as tmp:
        env = dict(os.environ, XDG_CACHE_HOME=tmp)
        default_user = envdir("XDG_DATA_HOME", Path.home() / ".local/share") / "flatpak"
        for key, default in [("FLATPAK_USER_DIR", default_user),
                             ("FLATPAK_SYSTEM_DIR", Path("/var/lib/flatpak"))]:
            if not (Path(env.get(key) or default) / "repo/config").is_file():
                env[key] = str(Path(tmp) / key)
        return subprocess.run(binary + ["info", scope, ref, *options], env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True)


def available(binary, scope, ref):
    return query(binary, scope, ref).returncode == 0


def deployment(binary, scope, ref):
    result = query(binary, scope, ref, "--show-ref", "--show-origin", "--show-commit")
    fields = result.stdout.split()
    if (result.returncode or len(fields) != 3 or fields[0] != ref
            or not re.fullmatch(r"[a-zA-Z0-9_.-]+", fields[1])
            or not re.fullmatch(r"[0-9a-f]{64}", fields[2])):
        return None
    return dict(ref=ref, origin=fields[1], commit=fields[2])


def run(cmd, dry):
    print("+", shlex.join(map(str, cmd)), flush=True)
    if not dry:
        subprocess.run(cmd, check=True)


def install_apps(a, inv):
    binary = flatpak(a)
    scope = "--system" if a.system else "--user"
    scopes = [scope] if a.system else ["--user", "--system"]
    refs = (RUNTIME, APP) if a.web_eid_only else (RUNTIME, DIGI, APP)
    missing = [ref for ref in refs
               if not any(available(binary, s, ref) for s in scopes)]
    if APP in missing and not a.bundle:
        raise ValueError(f"{APP} not installed; supply --bundle /absolute/path/web-eid.flatpak")
    if a.bundle and not a.bundle.is_file():
        raise ValueError(f"local bundle not found: {a.bundle}")
    for ref in missing:
        if ref == RUNTIME:
            print(f"required runtime missing: {ref}; installing from configured flathub")
        source = ["--bundle", str(a.bundle.resolve())] if ref == APP else ["flathub", ref]
        run(binary + ["install", scope, "-y", *source], a.dry_run)
        if not a.dry_run and ref != RUNTIME:
            identity = deployment(binary, scope, APP_REF if ref == APP else DIGI_REF)
            if not identity or (ref == DIGI and identity["origin"] != "flathub"):
                raise ValueError(f"cannot establish ownership of installed {ref}; leaving untracked")
            if identity not in inv.apps:
                inv.apps.append(identity)
                inv.save()


def detection():
    browsers = [b for b in ("firefox", "firefox-esr", "google-chrome", "google-chrome-stable",
                             "chromium", "chromium-browser") if shutil.which(b)]
    print("browser executables (packaging not verified):", ", ".join(browsers) or "none detected")
    for p in (Path("/usr/bin/web-eid"), Path("/usr/local/bin/web-eid"),
              *(d / MANIFEST for d in (Path("/etc/opt/chrome/native-messaging-hosts"),
                  Path("/etc/chromium/native-messaging-hosts"), Path("/usr/lib/mozilla/native-messaging-hosts"),
                  Path("/usr/lib64/mozilla/native-messaging-hosts")))):
        if os.path.lexists(p):
            print("existing host Web eID component:", p)


def install(a, layout, inv):
    detection()
    todo = plan_files(a, layout, inv)
    if not a.integration_only:
        install_apps(a, inv)
    for p, old, record, target in todo:
        print("register:", p)
        if a.dry_run:
            continue
        original = record["original"] if record else old
        needs_backup = original is not None and inspect(backup(p)) is None
        # Journal *both* recognizable outcomes before linking or replacing anything.
        rec = {"installed": target, "original": original, "previous": old,
               "pending": "install", "first_backup": needs_backup}
        inv.files[str(p)] = rec
        inv.save()
        if needs_backup:
            if old != original or inspect(p) != original:
                raise ValueError(f"cannot back up changed registration: {p}")
            os.link(p, backup(p), follow_symlinks=False)
            sync_directory(p.parent)
            print("backup:", backup(p))
        if target != old or (original and old and os.path.samefile(p, backup(p))):
            publish(p, *layout.files[p], old)
        inv.files[str(p)] = {"installed": target, "original": original}
        inv.save()


def uninstall(a, layout, inv):
    # Preflight the entire inventory before removing the launcher or any registrations.
    todo = []
    for name, rec in inv.files.items():
        p = absolute(Path(name))
        old = inspect(p)
        original = rec["original"]
        phase = rec.get("pending")
        allowed = [None, rec["installed"]]
        if phase in ("install", "restore"):
            allowed.append(rec["previous"])
        if phase in ("restore", "restored"):
            allowed.append(original)
        if old not in allowed or (phase == "restored" and old != original):
            raise ValueError(f"modified file; preserving installation: {p}")
        saved = inspect(backup(p)) if original else None
        if original and saved != original:
            # A crash can precede the very first backup link or follow final cleanup.
            if not (saved is None and old == original
                    and (rec.get("first_backup") or phase == "restored")):
                raise ValueError(f"backup missing or changed; preserving installation: {backup(p)}")
        stage = p.with_name(p.name + ".openeid-flatpak-restore")
        if original and inspect(stage) is not None:
            if phase != "restore" or saved is None or not os.path.samefile(stage, backup(p)):
                raise ValueError(f"unrecognized restore staging file: {stage}")
        todo.append((p, old, rec, saved, stage))
    for p, old, rec, saved, stage in todo:
        original = rec["original"]
        print("restore:" if original else "remove:", p)
        if a.dry_run:
            continue
        if inspect(p) != old:
            raise ValueError(f"destination changed during uninstall: {p}")
        if rec.get("pending") != "restored":
            rec.update(pending="restore", previous=old)
            inv.save()
            if saved:
                # The original inode (including xattrs and permissions) remains
                # linked at backup(p) until the restoration has been committed.
                if old is None:
                    os.link(backup(p), p)
                elif not os.path.samefile(backup(p), p):
                    if not stage.exists():
                        os.link(backup(p), stage)
                    os.replace(stage, p)
            elif original is None and old is not None:
                p.unlink()
            if p.parent.exists():
                sync_directory(p.parent)
            rec["pending"] = "restored"
            inv.save()
        if saved:
            if inspect(p) != original or not os.path.samefile(p, backup(p)):
                raise ValueError(f"restore changed; retaining backup: {backup(p)}")
            backup(p).unlink()
            sync_directory(p.parent)
        del inv.files[str(p)]
        inv.save()
    if a.remove_apps and inv.apps:
        binary = flatpak(a)
        scope = "--system" if a.system else "--user"
        for identity in list(inv.apps):
            ref = identity.get("ref") if isinstance(identity, dict) else None
            if ref not in (APP_REF, DIGI_REF) or deployment(binary, scope, ref) != identity:
                print("retaining ambiguous, changed or absent deployment:", identity, file=sys.stderr)
                continue
            run(binary + ["uninstall", scope, "-y", ref], a.dry_run)
            if not a.dry_run:
                inv.apps.remove(identity)
                inv.save()
    if inv.apps and not a.remove_apps:
        print("retaining installed apps and their inventory (use --remove-apps for removal)")
    if not inv.apps and not inv.files and inv.old and not a.dry_run:
        inv.path.unlink()
        sync_directory(inv.path.parent)


def doctor(a, layout):
    detection()
    errors = []
    for p, (data, mode) in layout.files.items():
        try:
            good = inspect(p, owner=0 if a.system else None) == fingerprint(data, mode)
        except (OSError, ValueError):
            good = False
        if not good:
            errors.append(f"missing or incorrect host file: {p}")
    try:
        binary = flatpak(a)
        for ref in (APP, DIGI, RUNTIME):
            if not any(available(binary, scope, ref) for scope in
                       (["--system"] if a.system else ["--user", "--system"])):
                errors.append(f"missing Flatpak ref: {ref}")
        if not os.access("/usr/bin/flatpak", os.X_OK):
            errors.append("launcher requires executable /usr/bin/flatpak")
    except ValueError as exc:
        errors.append(str(exc))
    socket = Path(os.environ.get("PCSCLITE_CSOCK_NAME") or "/run/pcscd/pcscd.comm")
    if not socket.is_socket():
        errors.append(f"missing pcscd socket: {socket} (enable host pcscd.socket)")
    elif not shutil.which("pcsc_scan"):
        errors.append("reader count unverified: install pcsc-tools for pcsc_scan -r")
    else:
        try:
            readers = subprocess.run(["pcsc_scan", "-r"], capture_output=True, timeout=5)
            if readers.returncode or not re.search(rb"(?m)^(?:\x1b\[[\d;]*m)*\d+: .+", readers.stdout):
                errors.append("no reader enumerated; check libccid/reader driver and pcscd")
        except subprocess.TimeoutExpired:
            errors.append("reader enumeration timed out; check reader and pcscd")
    for error in errors:
        print("CHECK:", error, file=sys.stderr)
    if not errors:
        print("local checks passed; verify extension discovery, reader and card in the native browser")
    return bool(errors)


def main():
    action = sys.argv[1]
    a = arguments(action)
    if a.system:
        os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
        os.umask(0o022)
        if action != "doctor" and not a.dry_run and os.geteuid() != 0:
            raise ValueError("system-wide writes require explicit --system as root; not escalating")
    elif os.geteuid() == 0 and action != "doctor":
        if os.environ.get("SUDO_UID") or not a.user:
            raise ValueError("use an ordinary desktop account for user integration; "
                             "root must explicitly select a scope, never --user under sudo")
    layout = Layout(a)
    if action == "doctor":
        return doctor(a, layout)
    write = not a.dry_run and (action == "install" or layout.state.exists())
    with verified_input(a), locked(layout.state, write, a.system):
        inv = Inventory(layout)
        if action == "install":
            install(a, layout, inv)
        else:
            uninstall(a, layout, inv)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f"openeid-flatpak: {error}")
