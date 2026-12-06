"""Host-only integration. Do not copy this installer into either sandbox."""

import argparse
import contextlib
import ctypes
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import stat
import struct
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
DIR_PATH = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW
DIR_READ = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
ACL_FILESYSTEMS = {b"ext2", b"ext3", b"ext4", b"xfs", b"btrfs", b"tmpfs", b"f2fs"}
PATH_ALTERNATIVES = ("choose trusted XDG data/state/config or explicit browser paths for user integration, "
                     "or ask an administrator about --system")
ACL_USER_OBJ, ACL_USER, ACL_GROUP_OBJ, ACL_GROUP, ACL_MASK, ACL_OTHER = (1, 2, 4, 8, 16, 32)
ACL_UNDEFINED_ID = 0xffffffff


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


class PathPolicy:
    def __init__(self, *, system=False, read_only=False):
        # main() requires root for system writes. System read-only checks must
        # require root-owned paths even when invoked by an ordinary user.
        self.uid = 0 if system and read_only else os.geteuid()
        self.group_write_exception = not system and self.uid != 0
        self.warned_group_write = set()


@contextlib.contextmanager
def readable_directory(fd):
    # fgetxattr, flock and fsync cannot operate on Linux O_PATH descriptors.
    opened = os.open(".", DIR_READ, dir_fd=fd)
    try:
        yield opened
    finally:
        os.close(opened)


def fd_mount_id(fd):
    with open(f"/proc/self/fdinfo/{fd}", "rb") as info:
        mount = re.search(rb"(?m)^mnt_id:[ \t]+([0-9]+)$", info.read(4096))
    return mount[1] if mount else None


def acl_filesystem(fd):
    # Select by the descriptor's mount, not a second lookup of the pathname.
    mount = fd_mount_id(fd)
    if mount:
        with open("/proc/self/mountinfo", "rb") as info:
            for line in info:
                if line.startswith(mount + b" "):
                    return line.partition(b" - ")[2].split(b" ", 1)[0] in ACL_FILESYSTEMS
    return False


def parse_acl(data):
    """Parse the Linux system.posix_acl_* xattr, including its canonical entry order."""
    header = struct.Struct("<I")
    entry = struct.Struct("<HHI")
    if (len(data) < header.size or (len(data) - header.size) % entry.size
            or header.unpack_from(data)[0] != 2):
        raise ValueError("invalid POSIX ACL encoding")
    acl = list(entry.iter_unpack(data[header.size:]))
    previous = (0, 0)
    has_mask = any(tag == ACL_MASK for tag, _, _ in acl)
    for tag, perm, ident in acl:
        named = tag in (ACL_USER, ACL_GROUP)
        if (tag not in (ACL_USER_OBJ, ACL_USER, ACL_GROUP_OBJ, ACL_GROUP, ACL_MASK, ACL_OTHER)
                or perm > 7 or (ident != ACL_UNDEFINED_ID) != named
                or (tag, ident) <= previous or (named and not has_mask)):
            raise ValueError("invalid POSIX ACL entry")
        previous = (tag, ident)
    if not {ACL_USER_OBJ, ACL_GROUP_OBJ, ACL_OTHER}.issubset(tag for tag, _, _ in acl):
        raise ValueError("missing POSIX ACL object entries")
    return acl


def acl_object_perms(acl):
    return {tag: perm for tag, perm, ident in acl if ident == ACL_UNDEFINED_ID}


def acl_writer(acl, perms):
    """Describe the first effective write grant to anyone other than the owner."""
    if perms[ACL_OTHER] & 2:
        return "other users"
    mask = perms.get(ACL_MASK, 7)
    for tag, perm, ident in acl:
        if not perm & mask & 2:
            continue
        if tag == ACL_GROUP_OBJ:
            return "the owning group"
        if tag == ACL_GROUP:
            return f"group {ident}"
        # Numeric IDs in named entries are not proof of the same identity
        # across mount views. Only the owner object gets the existing owner
        # trust; do not extend it to any named user or group.
        if tag == ACL_USER:
            return f"user {ident}"
    return None


def access_acl_check(path, fd, s):
    """Validate the access ACL, returning whether group write is a plain mode grant."""
    # The group mode bits may be a POSIX ACL mask. Treat ENODATA as an
    # authoritative absence of an extended ACL only on known filesystems.
    # This says nothing about who can hold the owning GID.
    try:
        if not acl_filesystem(fd):
            raise ValueError("filesystem not verified for POSIX ACLs")
        with readable_directory(fd) as opened:
            try:
                data = os.getxattr(opened, "system.posix_acl_access")
            except OSError as err:
                if err.errno == errno.ENODATA:
                    return True
                raise
        acl = parse_acl(data)
        perms = acl_object_perms(acl)
        mode = (perms[ACL_USER_OBJ] << 6) | (perms.get(ACL_MASK, perms[ACL_GROUP_OBJ]) << 3) | perms[ACL_OTHER]
        if ACL_MASK not in perms or mode != (s.st_mode & 0o777):
            raise ValueError("POSIX access ACL does not match the directory mode")
    except (OSError, ValueError) as err:
        raise ValueError(f"cannot verify group-writable directory: {path} ({err}); {PATH_ALTERNATIVES}") from err
    if writer := acl_writer(acl, perms):
        raise ValueError(f"unsafe group-writable directory: {path} (POSIX ACL grants write to {writer}); "
                         f"{PATH_ALTERNATIVES}")
    return False


def default_acl_check(path, fd, require_acl_support):
    try:
        data = os.getxattr(fd, "system.posix_acl_default")
    except OSError as err:
        if err.errno == errno.ENODATA or (err.errno == errno.ENOTSUP and not require_acl_support):
            return None
        raise ValueError(f"cannot verify default POSIX ACL: {path} ({err}); {PATH_ALTERNATIVES}") from err
    try:
        acl = parse_acl(data)
    except ValueError as err:
        raise ValueError(f"cannot verify default POSIX ACL: {path} ({err}); {PATH_ALTERNATIVES}") from err
    perms = acl_object_perms(acl)
    if writer := acl_writer(acl, perms):
        raise ValueError(f"unsafe default POSIX ACL on {path} (grants write to {writer}); {PATH_ALTERNATIVES}")
    return perms


def directory_access(path, fd, final, policy):
    s = os.fstat(fd)
    # Retain the existing owner gate in this mount view. That doesn't establish
    # identity equivalence with a different mount of the same inode.
    if s.st_uid not in (0, policy.uid):
        expected = f"0 or {policy.uid}" if policy.uid else "0"
        raise ValueError(f"unsafe directory owner: {path} (UID {s.st_uid}, expected {expected}); "
                         f"{PATH_ALTERNATIVES}")
    if s.st_mode & 0o022:
        if s.st_mode & stat.S_ISVTX:
            if final:
                raise ValueError(f"unsafe writable sticky directory as installation parent: {path}; "
                                 f"{PATH_ALTERNATIVES}")
            return True, False
        if s.st_mode & 0o002:
            raise ValueError(f"world-writable directory: {path}; {PATH_ALTERNATIVES}")
        if not policy.group_write_exception or s.st_uid != policy.uid:
            raise ValueError(f"group-writable directory: {path} (exception is only for user-owned "
                             f"directories in non-root user scope); {PATH_ALTERNATIVES}")
        # Linux treats leading slashes alike; normalize only the warning key.
        warning_key = "/" + str(path).lstrip("/")
        if access_acl_check(path, fd, s) and warning_key not in policy.warned_group_write:
            print(f"warning: group-writable directory: {path} (owning group GID {s.st_gid}); "
                  "group members can modify or replace browser registrations or the launcher. "
                  "If unintended, remove group write permission or choose trusted paths.", file=sys.stderr)
            policy.warned_group_write.add(warning_key)
        return False, True
    return False, False


def new_directory_mode(mode, path, default):
    # The Linux kernel ignores umask when a default ACL supplies permissions.
    # Carry the single-threaded installer's umask into the mkdir mode itself.
    mask = os.umask(0o077)
    os.umask(mask)
    requested = mode & ~mask
    owner = (requested >> 6) & 7
    if default is not None:
        owner &= default[ACL_USER_OBJ]
    if owner != 7:
        raise ValueError(f"cannot create usable directory: {path} (umask/default POSIX ACL would deny "
                         f"owner read, write or search); {PATH_ALTERNATIVES}")
    # A default ACL is copied unchanged to new subdirectories. With a single
    # creation mode, this owner check covers all missing descendants as well.
    return requested


class DirectoryAnchor:
    """Identity of the nearest checked directory that existed at preflight."""
    def __init__(self, path, fd):
        self.path = path
        self.identity = os.fstat(fd)
        try:
            self.mount_id = fd_mount_id(fd)
        except OSError as err:
            raise ValueError(f"cannot verify planned directory mount: {path} ({err})") from err
        if self.mount_id is None:
            raise ValueError(f"cannot verify planned directory mount: {path}")

    def check(self, path, fd):
        if path == self.path:
            current = DirectoryAnchor(path, fd)
            if not os.path.samestat(self.identity, current.identity) or self.mount_id != current.mount_id:
                raise ValueError(f"planned directory changed before mutation: {path}")


@contextlib.contextmanager
def directory_walk(directory, *, create=False, plan_create=False, mode=0o755, policy=None, anchor=None):
    """Yield the destination fd (possibly missing) and its nearest checked path/fd."""
    directory = absolute(directory)
    if anchor is not None and not directory.is_relative_to(anchor.path):
        raise ValueError(f"planned directory is not an ancestor of {directory}: {anchor.path}")
    policy = policy or PathPolicy()
    current = Path(directory.anchor)
    fd = os.open(current, DIR_PATH)
    try:
        sticky, require_acl_support = directory_access(current, fd, current == directory, policy)
        if anchor is not None:
            anchor.check(current, fd)
        for name in directory.parts[1:]:
            parent = current
            current = parent / name
            try:
                child = os.open(name, DIR_PATH, dir_fd=fd)
            except FileNotFoundError:
                if anchor is not None and anchor.path.is_relative_to(current):
                    raise ValueError(f"planned directory disappeared before mutation: {anchor.path}") from None
                # Sticky protects an existing, separately checked trusted-owned
                # child from rename/unlink by other writers. It cannot reserve
                # a missing name, and a writable sticky leaf is never safe.
                if sticky:
                    raise ValueError(f"missing trusted child {current} below writable sticky directory "
                                     f"{parent}; {PATH_ALTERNATIVES}") from None
                if create or plan_create:
                    with readable_directory(fd) as opened:
                        default = default_acl_check(parent, opened, require_acl_support)
                        requested = new_directory_mode(mode, current, default)
                        if create:
                            verify_parent(parent, fd, policy, anchor=anchor)
                            os.mkdir(name, requested, dir_fd=fd)
                            os.fsync(opened)
                            verify_parent(parent, fd, policy, anchor=anchor)
                if not create:
                    yield None, parent, fd
                    return
                child = os.open(name, DIR_PATH, dir_fd=fd)
            except OSError as err:
                if err.errno in (errno.ENOTDIR, errno.ELOOP):
                    raise ValueError(f"unsafe directory: {current} (symlink or not a directory); "
                                     f"{PATH_ALTERNATIVES}") from err
                raise
            os.close(fd)
            fd = child
            # Always check every component: an earlier private directory is
            # not evidence that a later writable directory is safe.
            sticky, require_acl_support = directory_access(current, fd, current == directory, policy)
            if anchor is not None:
                anchor.check(current, fd)
        yield fd, current, fd
    finally:
        os.close(fd)


@contextlib.contextmanager
def directory_fd(directory, **options):
    with directory_walk(directory, **options) as (fd, _, _):
        yield fd


def check_dirs(directory, create=False, mode=0o755, *, policy=None):
    with directory_fd(directory, create=create, mode=mode, policy=policy):
        pass


def sync_at(fd):
    with readable_directory(fd) as opened:
        os.fsync(opened)


def verify_parent(path, fd, policy, *, anchor=None):
    """Detect a moved or rebound parent without mutating the new pathname."""
    walk = directory_fd(path, policy=policy) if anchor is None else directory_fd(path, policy=policy, anchor=anchor)
    try:
        with walk as current:
            if current is not None and os.path.samestat(os.fstat(current), os.fstat(fd)):
                # When procfs provides mount IDs, detect even a rebound view
                # of the same inode. On mode-only paths allow chroots without
                # procfs; the device/inode check still prevents unrelated I/O.
                try:
                    same_mount = fd_mount_id(current) == fd_mount_id(fd)
                except OSError:
                    same_mount = True
                if same_mount:
                    return
    except (OSError, ValueError) as err:
        raise ValueError(f"registered directory changed during operation: {path} ({err})") from err
    raise ValueError(f"registered directory changed during operation: {path}")


def check_publication(directory, fd):
    with readable_directory(fd) as opened:
        default_acl_check(directory, opened, bool(os.fstat(fd).st_mode & 0o022))


def fingerprint(data, mode):
    return [hashlib.sha256(data).hexdigest(), stat.S_IMODE(mode)]


def read_at(p, parent_fd, owner):
    """Read and identify the same bounded regular file, without following a symlink."""
    def validate(s):
        if stat.S_ISLNK(s.st_mode):
            raise ValueError(f"unsafe file: {p} is a symlink; expected a regular file")
        if not stat.S_ISREG(s.st_mode):
            raise ValueError(f"unsafe file: {p} is not a regular file")
        if s.st_uid != owner:
            raise ValueError(f"unsafe file owner: {p} (UID {s.st_uid}, expected {owner}); review it manually")
        if s.st_mode & 0o022:
            # The group mode bit is the ceiling for named POSIX ACL writers.
            # Unlike directories we do not make a mask-only exception for files.
            writable = "world-writable" if s.st_mode & 0o002 else "group-writable"
            raise ValueError(f"{writable} file: {p} (mode {stat.S_IMODE(s.st_mode):04o}); "
                             "review it manually before retrying; it will not be used, backed up, or restored")
        if s.st_size > LIMIT:
            raise ValueError(f"oversized file: {p}")

    if parent_fd is None:
        return None
    try:
        entry = os.stat(p.name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    # Check before opening to avoid devices and FIFOs. Entries can still
    # change, especially in warned group-writable paths; validate the opened inode.
    validate(entry)
    fd = os.open(p.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd)
    with os.fdopen(fd, "rb") as src:
        s = os.fstat(fd)
        validate(s)
        if not os.path.samestat(entry, s):
            raise ValueError(f"file changed while opening: {p}")
        data = src.read(LIMIT + 1)
        after = os.fstat(fd)
        if len(data) > LIMIT:
            raise ValueError(f"oversized file: {p}")
        validate(after)
        if (s.st_ctime_ns, s.st_mtime_ns, s.st_size) != (after.st_ctime_ns, after.st_mtime_ns, after.st_size):
            raise ValueError(f"file changed while reading: {p}")
        return data, s


def file_snapshot(entry):
    return (fingerprint(entry[0], entry[1].st_mode), entry[1]) if entry is not None else None


def file_at(p, fd, owner):
    return file_snapshot(read_at(p, fd, owner))


def digest(file):
    return file[0] if file is not None else None


def same_file(left, right):
    return left is not None and right is not None and os.path.samestat(left[1], right[1])


def same_snapshot(left, right):
    return (left is None and right is None) or (same_file(left, right) and digest(left) == digest(right))


def inspect(p, *, policy):
    with directory_fd(p.parent, policy=policy) as fd:
        return digest(file_at(p, fd, policy.uid))


def entry_is(p, fd, expected):
    try:
        entry = os.stat(p.name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return expected is None
    return expected is not None and os.path.samestat(entry, expected)


def require_entry(p, fd, expected):
    if not entry_is(p, fd, expected):
        raise ValueError(f"file entry changed during operation: {p}")


def link_at(source, dest, fd, identity):
    require_entry(source, fd, identity)
    # Linking a new name never overwrites an existing entry.
    os.link(source.name, dest.name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
    require_entry(dest, fd, identity)


def replace_at(source, dest, fd, identity, old):
    require_entry(source, fd, identity)
    require_entry(dest, fd, old)
    os.replace(source.name, dest.name, src_dir_fd=fd, dst_dir_fd=fd)
    require_entry(dest, fd, identity)


def unlink_at(p, fd, identity):
    require_entry(p, fd, identity)
    os.unlink(p.name, dir_fd=fd)


def publish(p, data, mode, old, *, fd, policy, anchor=None):
    verify_parent(p.parent, fd, policy, anchor=anchor)
    check_publication(p.parent, fd)
    while True:
        tmp = p.with_name(".openeid-" + secrets.token_hex(16))
        try:
            out_fd = os.open(tmp.name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                             0o600, dir_fd=fd)
            break
        except FileExistsError:
            continue
    with os.fdopen(out_fd, "wb") as out:
        identity = os.fstat(out_fd)
        try:
            out.write(data)
            out.flush()
            os.fchmod(out_fd, mode)
            os.fsync(out_fd)
            identity = os.fstat(out_fd)
            if identity.st_uid != policy.uid or stat.S_IMODE(identity.st_mode) != mode:
                raise ValueError(f"could not establish required file ownership or mode: {p}")
            if not same_snapshot(file_at(p, fd, policy.uid), old):
                raise ValueError(f"destination changed during installation: {p}")
            verify_parent(p.parent, fd, policy, anchor=anchor)
            if old is None:
                link_at(tmp, p, fd, identity)
            else:
                replace_at(tmp, p, fd, identity, old[1])
        finally:
            if entry_is(tmp, fd, identity):
                os.unlink(tmp.name, dir_fd=fd)
            sync_at(fd)
    verify_parent(p.parent, fd, policy, anchor=anchor)
    return fingerprint(data, mode), identity


class Inventory:
    def __init__(self, layout, policy, fd):
        self.policy = policy
        self.fd = fd
        self.path = layout.state / "inventory.json"
        if fd is not None:
            verify_parent(self.path.parent, fd, policy)
        entry = read_at(self.path, fd, policy.uid)
        self.old = file_snapshot(entry)
        if self.old and digest(self.old)[1] != 0o600:
            raise ValueError(f"unsafe inventory permissions: {self.path}")
        self.data = json.loads(entry[0]) if entry is not None else {"version": 1, "files": {}, "apps": []}
        if self.data["version"] != 1:
            raise ValueError("unrecognized inventory version")
        self.files = self.data["files"]
        self.apps = self.data["apps"]

    def preflight_save(self):
        if self.fd is not None:
            verify_parent(self.path.parent, self.fd, self.policy)
            check_publication(self.path.parent, self.fd)

    def save(self):
        data = (json.dumps(self.data, indent=2, sort_keys=True) + "\n").encode()
        self.old = publish(self.path, data, 0o600, self.old, fd=self.fd, policy=self.policy)

    def remove(self):
        verify_parent(self.path.parent, self.fd, self.policy)
        if not same_snapshot(file_at(self.path, self.fd, self.policy.uid), self.old):
            raise ValueError(f"inventory changed during uninstall: {self.path}")
        unlink_at(self.path, self.fd, self.old[1])
        sync_at(self.fd)
        verify_parent(self.path.parent, self.fd, self.policy)


@contextlib.contextmanager
def locked(directory, write, system=False, *, plan_create=False, policy=None):
    policy = policy or PathPolicy(system=system, read_only=not write)
    if system and write:
        # If an administrator is bootstrapping a fresh root, only our own leaf
        # inventory directory should be private, never its /var/lib ancestor.
        check_dirs(directory.parent, create=True, mode=0o755, policy=policy)
    with directory_fd(directory, create=write, plan_create=plan_create, mode=0o700, policy=policy) as fd:
        if fd is None:
            yield None
            return
        s = os.fstat(fd)
        if s.st_uid != policy.uid or s.st_mode & 0o077:
            raise ValueError(f"expected private inventory directory (0700): {directory}")
        with readable_directory(fd) as opened:
            fcntl.flock(opened, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
            yield fd


def backup(p):
    return p.with_name(p.name + ".openeid-flatpak-backup")


def needs_publish(old, saved, original, target):
    # Even when the contents already match, break any backup hard link.
    return digest(old) != target or (original is not None and (saved is None or same_file(old, saved)))


def plan_files(a, layout, inv):
    todo = []
    for p, (data, mode) in layout.files.items():
        with directory_walk(p.parent, plan_create=True, policy=inv.policy) as (fd, nearest, nearest_fd):
            old = file_at(p, fd, inv.policy.uid)
            current = digest(old)
            record = inv.files.get(str(p))
            target = fingerprint(data, mode)
            original = record["original"] if record else current
            saved = None
            if record:
                phase = record.get("pending")
                if phase not in (None, "install"):
                    raise ValueError(f"uninstall interrupted; rerun uninstall before installing: {p}")
                if original:
                    saved = file_at(backup(p), fd, inv.policy.uid)
                    if digest(saved) != original and not (
                            saved is None and phase == "install" and record.get("first_backup")
                            and current == original):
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
                if file_at(backup(p), fd, inv.policy.uid) is not None:
                    raise ValueError(f"backup already exists: {backup(p)}")
            if fd is not None and needs_publish(old, saved, original, target):
                check_publication(p.parent, fd)
            todo.append((p, old, original, target, saved, DirectoryAnchor(nearest, nearest_fd)))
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
    if any(ref != RUNTIME for ref in missing):
        inv.preflight_save()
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
    if todo:
        inv.preflight_save()
    if not a.integration_only:
        install_apps(a, inv)
    if not a.dry_run:
        # Check all recorded anchors after Flatpak, before the first registration
        # write. Each operation then rechecks its anchor on the checked walk.
        for *_, anchor in todo:
            with directory_fd(anchor.path, policy=inv.policy, anchor=anchor):
                pass
    for p, old, original, target, saved, anchor in todo:
        print("register:", p)
        if a.dry_run:
            continue
        # A previously missing directory may have been created by an earlier
        # output. Bind it only through the original verified anchor, and run
        # the ordinary safety and file-snapshot checks on every new component.
        with directory_fd(p.parent, create=anchor.path != p.parent, policy=inv.policy, anchor=anchor) as fd:
            if (not same_snapshot(file_at(p, fd, inv.policy.uid), old)
                    or (original and not same_snapshot(file_at(backup(p), fd, inv.policy.uid), saved))):
                raise ValueError(f"registration or backup changed during installation: {p}")
            needs_backup = original is not None and saved is None
            publishing = needs_publish(old, saved, original, target)
            if publishing:
                check_publication(p.parent, fd)
            # Journal *both* recognizable outcomes before linking or replacing anything.
            if needs_backup and digest(old) != original:
                raise ValueError(f"cannot back up changed registration: {p}")
            inv.files[str(p)] = {"installed": target, "original": original, "previous": digest(old),
                                 "pending": "install", "first_backup": needs_backup}
            inv.save()
            verify_parent(p.parent, fd, inv.policy, anchor=anchor)
            if needs_backup:
                link_at(p, backup(p), fd, old[1])
                sync_at(fd)
                verify_parent(p.parent, fd, inv.policy, anchor=anchor)
                print("backup:", backup(p))
            if publishing:
                publish(p, *layout.files[p], old, fd=fd, policy=inv.policy, anchor=anchor)
            inv.files[str(p)] = {"installed": target, "original": original}
            inv.save()
            verify_parent(p.parent, fd, inv.policy, anchor=anchor)


def uninstall(a, layout, inv):
    # Preflight the entire inventory before removing the launcher or any registrations.
    todo = []
    for name, rec in inv.files.items():
        p = absolute(Path(name))
        with directory_walk(p.parent, policy=inv.policy) as (fd, nearest, nearest_fd):
            old = file_at(p, fd, inv.policy.uid)
            current = digest(old)
            original = rec["original"]
            phase = rec.get("pending")
            allowed = [None, rec["installed"]]
            if phase in ("install", "restore"):
                allowed.append(rec["previous"])
            if phase in ("restore", "restored"):
                allowed.append(original)
            if current not in allowed or (phase == "restored" and current != original):
                raise ValueError(f"modified file; preserving installation: {p}")
            saved = file_at(backup(p), fd, inv.policy.uid) if original else None
            if original and digest(saved) != original:
                # A crash can precede the very first backup link or follow final cleanup.
                if not (saved is None and current == original
                        and (rec.get("first_backup") or phase == "restored")):
                    raise ValueError(f"backup missing or changed; preserving installation: {backup(p)}")
            stage = p.with_name(p.name + ".openeid-flatpak-restore")
            staged = file_at(stage, fd, inv.policy.uid) if original else None
            if staged and (phase != "restore" or not same_file(staged, saved)):
                raise ValueError(f"unrecognized restore staging file: {stage}")
            todo.append((p, old, rec, saved, stage, staged, DirectoryAnchor(nearest, nearest_fd)))
    if todo or (a.remove_apps and inv.apps):
        inv.preflight_save()
    for p, old, rec, saved, stage, staged, anchor in todo:
        original = rec["original"]
        print("restore:" if original else "remove:", p)
        if a.dry_run:
            continue
        with directory_fd(p.parent, policy=inv.policy, anchor=anchor) as fd:
            if fd is not None and anchor.path != p.parent:
                raise ValueError(f"registered directory changed during uninstall: {p.parent}")
            if (not same_snapshot(file_at(p, fd, inv.policy.uid), old)
                    or (original and (not same_snapshot(file_at(backup(p), fd, inv.policy.uid), saved)
                                      or not same_snapshot(file_at(stage, fd, inv.policy.uid), staged)))):
                raise ValueError(f"destination, backup or staging file changed during uninstall: {p}")
            if rec.get("pending") != "restored":
                rec.update(pending="restore", previous=digest(old))
                inv.save()
                if fd is not None:
                    verify_parent(p.parent, fd, inv.policy, anchor=anchor)
                if saved:
                    # Preserve the original inode (including its xattrs and
                    # permissions) at backup(p) until restoration is committed.
                    if old is None:
                        link_at(backup(p), p, fd, saved[1])
                    elif not same_file(saved, old):
                        if staged is None:
                            link_at(backup(p), stage, fd, saved[1])
                        replace_at(stage, p, fd, saved[1], old[1])
                    if (old is None or same_file(saved, old)) and staged:
                        unlink_at(stage, fd, staged[1])
                elif original is None and old is not None:
                    unlink_at(p, fd, old[1])
                if fd is not None:
                    sync_at(fd)
                    verify_parent(p.parent, fd, inv.policy, anchor=anchor)
                rec["pending"] = "restored"
                inv.save()
            if saved:
                if (not same_snapshot(file_at(p, fd, inv.policy.uid), saved)
                        or not same_snapshot(file_at(backup(p), fd, inv.policy.uid), saved)):
                    raise ValueError(f"restore changed; retaining backup: {backup(p)}")
                verify_parent(p.parent, fd, inv.policy, anchor=anchor)
                unlink_at(backup(p), fd, saved[1])
                sync_at(fd)
                verify_parent(p.parent, fd, inv.policy, anchor=anchor)
            del inv.files[str(p)]
            inv.save()
            if fd is not None:
                verify_parent(p.parent, fd, inv.policy, anchor=anchor)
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
        inv.remove()


def doctor(a, layout):
    detection()
    errors = []
    policy = PathPolicy(system=a.system, read_only=True)
    for p, (data, mode) in layout.files.items():
        try:
            good = inspect(p, policy=policy) == fingerprint(data, mode)
        except (OSError, ValueError) as err:
            errors.append(f"cannot verify host file {p}: {err}")
            continue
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
    policy = PathPolicy(system=a.system, read_only=a.dry_run)
    write = not a.dry_run and (action == "install" or layout.state.exists())
    with verified_input(a), locked(layout.state, write, a.system,
                                   plan_create=action == "install", policy=policy) as inventory_fd:
        inv = Inventory(layout, policy, inventory_fd)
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
