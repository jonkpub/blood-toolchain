"""Read-only resolution of the reviewed managed Blood archive contract.

No installer, activation, download, subprocess execution or cache writes.
The archive is independently pinned by this provider's reviewed source.
The returned paths are a point-in-time observation, not an execution lease.
"""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import stat
import sys
import tarfile
import time

import safe_git as storage
import private_files as private

ROOT = Path(__file__).absolute().parents[1]
MAX_BYTES = 1024**3
MAX_FILES = 4096
JSON_LIMIT = 2 * 1024**2
HEX = re.compile(r"[0-9a-f]{64}\Z")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+\Z")
PLATFORM = "linux-x86_64-glibc"
PLATFORM_ID = {"os": "linux", "arch": "x86_64", "abi": "glibc"}
require = storage.require


def supported():
    require(sys.platform == "linux" and platform.machine() == "x86_64"
            and platform.libc_ver()[0] == "glibc",
            "managed resolver held on unsupported platform")


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True).encode("ascii") + b"\n"


def strict_json(raw):
    def unique(pairs):
        output = {}
        for key, value in pairs:
            require(key not in output, "duplicate receipt key")
            output[key] = value
        return output
    return json.loads(raw, object_pairs_hook=unique)


def digest(value):
    require(type(value) is str and HEX.fullmatch(value), "invalid receipt digest")
    return value


def relative(value):
    require(type(value) is str and 0 < len(value) <= 512 and "\\" not in value,
            "invalid archive path")
    parts = value.split("/")
    require(len(parts) <= 32, "archive depth limit")
    for part in parts:
        require(part not in ("", ".", "..") and len(part) <= 128
                and re.fullmatch(r"[A-Za-z0-9._+ -]+", part)
                and part == part.strip(), "invalid archive path component")
        lower = part.lower()
        require(lower not in (".git", ".env", "key", "credentials", "session.json", "handoff.json")
                and not lower.startswith((".env.", "id_rsa", "id_ed25519"))
                and not lower.endswith((".pem", ".key", ".p12", ".mobileprovision")),
                "private path forbidden in archive manifest")
    return parts


class LinuxArchive:
    platform = "linux-x86_64"
    platform_id = PLATFORM_ID

    @staticmethod
    def mount_id(fd):
        return storage.mount_id(fd)

    @staticmethod
    def check_input(directory, name):
        mounts = storage.mount_table()
        storage.canonical(str(directory), existing=True, mounts=mounts)
        storage.admitted_mount(directory / name, directory, mounts)


def bounded_read(parent, name, *, mount, limit=JSON_LIMIT, private_receipt=True, host=LinuxArchive):
    with private.regular(parent, name) as fd:
        st = os.fstat(fd)
        require(host.mount_id(fd) == mount and st.st_size <= limit
                and (not private_receipt or not st.st_mode & 0o077),
                "unsafe or oversized resolver receipt")
        chunks, remaining = [], st.st_size
        while remaining:
            chunk = os.read(fd, min(remaining, 65536))
            require(bool(chunk), "resolver receipt shortened")
            chunks.append(chunk)
            remaining -= len(chunk)
        require(not os.read(fd, 1), "resolver receipt grew")
        private.unchanged(fd, parent, name)
        require(storage.signature(os.fstat(fd)) == storage.signature(st),
                "resolver receipt changed")
        return b"".join(chunks)


def pin(version, *, root=ROOT, host=LinuxArchive):
    require(type(version) is str and VERSION.fullmatch(version), "invalid Blood version")
    directory = root / "core"
    host.check_input(directory, "SHA256SUMS")
    with private.directory(str(directory)) as parent:
        raw = bounded_read(parent, "SHA256SUMS", mount=host.mount_id(parent),
                           limit=65536, private_receipt=False, host=host)
    pins = {}
    for line in raw.decode("ascii").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  (blood-[0-9]+\.[0-9]+\.[0-9]+-(?:linux-x86_64|linux-arm64|macos-arm64)\.tar\.gz)", line)
        require(match is not None and match[2] not in pins, "invalid provider archive pin")
        pins[match[2]] = match[1]
    filename = f"blood-{version}-{host.platform}.tar.gz"
    require(filename in pins, "requested version/platform not pinned by provider")
    return filename, pins[filename]


class Deadline:
    def __init__(self):
        self.end = time.monotonic() + 30
    def check(self):
        require(time.monotonic() < self.end, "managed resolver time limit")


def hash_fd(fd, size, deadline):
    require(0 <= size <= MAX_BYTES, "file size limit")
    h, remaining = hashlib.sha256(), size
    while remaining:
        deadline.check()
        chunk = os.read(fd, min(remaining, 1024 * 1024))
        require(bool(chunk), "file shortened during verification")
        remaining -= len(chunk)
        h.update(chunk)
    require(not os.read(fd, 1), "file grew during verification")
    return h.hexdigest()


@contextlib.contextmanager
def checked_archive(archive, expected_name, archive_sha, deadline, *, host=LinuxArchive):
    """Pin the archive descriptor across either full expansion or indexed lookup."""
    require(archive.name == expected_name, "wrong pinned archive filename")
    host.check_input(archive.parent, archive.name)
    with private.directory(str(archive.parent)) as parent, private.regular(parent, archive.name) as fd:
        st = os.fstat(fd)
        require(host.mount_id(fd) == host.mount_id(parent), "archive mount changed")
        require(hash_fd(fd, st.st_size, deadline) == archive_sha,
                "archive digest does not match provider pin")
        os.lseek(fd, 0, os.SEEK_SET)
        yield fd
        private.unchanged(fd, parent, archive.name)
        require(storage.signature(os.fstat(fd)) == storage.signature(st), "archive changed")


def archive_manifest(archive, version, expected_name, archive_sha, deadline, *, host=LinuxArchive):
    with checked_archive(archive, expected_name, archive_sha, deadline, host=host) as fd:
        files, seen, directories, total = {}, {}, set(), 0
        with os.fdopen(os.dup(fd), "rb") as stream, tarfile.open(fileobj=stream, mode="r:gz") as tar:
            for member in tar:
                deadline.check()
                parts = relative(member.name)
                name = member.name
                folded = name.casefold()
                require(folded not in seen and len(seen) < MAX_FILES
                        and parts[0].casefold() != "toolchain.json"
                        and (member.isfile() or member.isdir()) and not member.issparse(),
                        "unsafe or ambiguous archive entry")
                seen[folded] = name
                if member.isdir():
                    require(member.size == 0, "invalid archive directory size")
                    directories.add(name)
                    continue
                total += member.size
                require(member.size >= 0 and total <= MAX_BYTES, "expanded archive limit")
                h, remaining = hashlib.sha256(), member.size
                with tar.extractfile(member) as source:
                    while remaining:
                        deadline.check()
                        chunk = source.read(min(remaining, 1024 * 1024))
                        require(bool(chunk), "truncated archive member")
                        h.update(chunk)
                        remaining -= len(chunk)
                files[name] = dict(path=name, sha256=h.hexdigest(), size=member.size,
                                   mode=0o755 if member.mode & 0o100 else 0o644)
    expected_dirs = set()
    for name in files:
        parts = name.split("/")
        expected_dirs.update("/".join(parts[:i]) for i in range(1, len(parts)))
    require(directories <= expected_dirs and not expected_dirs.intersection(files),
            "empty directory or file/ancestor collision in archive")
    paths = list(files) + list(expected_dirs)
    require(len({p.casefold() for p in paths}) == len(paths), "archive path casefold collision")
    for name in ("blood", "blood-dev", "share/skill/SKILL.md",
                 "share/skill/.version", "std-store/sysroot.k2"):
        require(name in files, "archive lacks required compiler/skill/std-store")
    require(files["blood"]["mode"] == files["blood-dev"]["mode"] == 0o755,
            "archive compiler not executable")
    require(files["share/skill/.version"]["size"] <= 64, "oversized archive skill identity")
    manifest = dict(schema=1, name="blood", version=version, archive_sha256=archive_sha,
                    platform=host.platform_id, files=sorted(files.values(), key=lambda item: item["path"]))
    return manifest, files, expected_dirs


def boot_identity():
    with open("/proc/sys/kernel/random/boot_id", "r", encoding="ascii") as stream:
        value = stream.read(38)
    require(re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\n", value),
            "kernel boot identity unavailable")
    return value[:-1]


def root_binding(fd):
    st = os.fstat(fd)
    private.verify_dir(fd, destination=True)
    require(stat.S_IMODE(st.st_mode) == 0o700, "managed authority must be private")
    namespace = os.readlink("/proc/self/ns/mnt")
    require(re.fullmatch(r"mnt:\[[0-9]+\]", namespace), "mount namespace identity unavailable")
    return dict(schema=2, uid=st.st_uid, device=st.st_dev, inode=st.st_ino,
                mount=storage.mount_id(fd), boot=boot_identity(), mount_namespace=namespace)


def lock_binding(fd):
    st = os.fstat(fd)
    private.verify_regular(st)
    private.verify_acl(fd)
    require(stat.S_IMODE(st.st_mode) == 0o600 and st.st_size == 0, "unsafe managed authority lock")
    return dict(device=st.st_dev, inode=st.st_ino, mount=storage.mount_id(fd))


@contextlib.contextmanager
def descend(parent, parts, mount, *, host=LinuxArchive):
    fd = os.dup(parent)
    try:
        for name in parts:
            child = os.open(name, private.DIR, dir_fd=fd)
            os.close(fd)
            fd = child
            private.verify_dir(fd, destination=True)
            require(host.mount_id(fd) == mount, "managed directory mount changed")
        yield fd
    finally:
        os.close(fd)


def verify_tree(parent, files, dirs, mount, deadline, version, manifest_bytes, *, host=LinuxArchive):
    seen = set()
    identities = {}
    directory_count = 0
    def walk(fd, prefix=""):
        nonlocal directory_count
        before = storage.signature(os.fstat(fd))
        identities[prefix] = before
        with os.scandir(fd) as entries:
            for entry in entries:
                deadline.check()
                name = prefix + entry.name
                if manifest_bytes is not None and not prefix and name == "toolchain.json":
                    require(bounded_read(fd, name, mount=mount) == manifest_bytes,
                            "installed manifest differs from authenticated archive")
                    seen.add(name)
                elif name in dirs:
                    directory_count += 1
                    require(directory_count <= MAX_FILES, "tree directory limit")
                    with descend(fd, [entry.name], mount, host=host) as child:
                        identity = private.identity(os.fstat(child))
                        walk(child, name + "/")
                        require(private.identity(os.stat(entry.name, dir_fd=fd, follow_symlinks=False))
                                == identity, "managed directory replaced")
                elif name in files:
                    expected = files[name]
                    with private.regular(fd, entry.name) as item:
                        st = os.fstat(item)
                        modes = {expected["mode"]}
                        if manifest_bytes is None:
                            modes.add(expected["mode"] & ~0o222)
                        require(host.mount_id(item) == mount
                                and stat.S_IMODE(st.st_mode) in modes
                                and st.st_size == expected["size"], "managed file metadata mismatch")
                        require(hash_fd(item, st.st_size, deadline) == expected["sha256"],
                                "managed file bytes differ from authenticated archive")
                        private.unchanged(item, fd, entry.name)
                        require(storage.signature(os.fstat(item)) == storage.signature(st),
                                "managed file changed while verifying")
                        identities[name] = storage.signature(st)
                    seen.add(name)
                else:
                    # Never read unknown entry contents, even a regular file.
                    raise ValueError("unknown entry in managed compiler tree")
        require(storage.signature(os.fstat(fd)) == before, "managed directory changed while verifying")
    walk(parent)
    required = set(files) if manifest_bytes is None else set(files) | {"toolchain.json"}
    require(seen == required, "missing managed compiler file or manifest")
    with descend(parent, ["share", "skill"], mount, host=host) as skill:
        raw = bounded_read(skill, ".version", mount=mount, limit=64, private_receipt=False, host=host)
        require(raw.decode("ascii").strip() == version, "packaged skill version mismatch")
    return identities


def authority(parent, root, held, identity, marker):
    require(root_binding(parent) == identity, "managed authority root changed")
    with private.directory(str(root)) as current:
        require(root_binding(current) == identity, "managed authority path replaced")
    raw = bounded_read(parent, ".workstation-generation-store", mount=identity["mount"])
    require(raw == marker, "managed authority marker changed")
    private.unchanged(held, parent, ".generation.lock")
    record = strict_json(marker)
    require(lock_binding(held) == record["lock"], "managed authority lock replaced")
    pointer = strict_json(bounded_read(parent, "active.json", mount=identity["mount"]))
    require(type(pointer) is dict and set(pointer) == {"schema", "active", "previous"}
            and type(pointer["schema"]) is int and pointer["schema"] == 1,
            "invalid authority pointer")
    if pointer["active"] is None:
        require(pointer["previous"] is None, "invalid empty authority pointer")
    else:
        digest(pointer["active"])
        if pointer["previous"] is not None:
            digest(pointer["previous"])
            require(pointer["previous"] != pointer["active"], "invalid authority rollback pointer")


def resolve(home, archive, version, *, provider_root=ROOT):
    supported()
    deadline = Deadline()
    archive = Path(archive)
    home = Path(home)
    # Do not accept a caller-managed alternate store or a legacy compiler path.
    require(str(home) != "/" and home.is_absolute(), "canonical HOME required")
    root = home / ".local/opt/workstation"
    expected_name, archive_sha = pin(version, root=provider_root)
    mounts = storage.mount_table()
    storage.canonical(str(root), existing=True, mounts=mounts)
    require(not any(point != root and point.is_relative_to(root) for point, _, _ in mounts),
            "nested managed mount held before traversal")
    with private.directory(str(root)) as parent, private.regular(parent, ".generation.lock") as held:
        identity = root_binding(parent)
        marker = bounded_read(parent, ".workstation-generation-store", mount=identity["mount"])
        record = strict_json(marker)
        profile = record.get("profile") if type(record) is dict else None
        require(profile in ("desktop", "headless", "agent"), "unknown managed authority profile")
        bound_lock = lock_binding(held)
        require(bound_lock["mount"] == identity["mount"]
                and marker == encoded(identity | {"profile": profile, "lock": bound_lock}),
                "unadmitted managed authority or lock binding")
        fcntl.flock(held, fcntl.LOCK_SH | fcntl.LOCK_NB)
        authority(parent, root, held, identity, marker)
        ledger = bounded_read(parent, "toolchain-admissions.json", mount=identity["mount"])
        admissions = strict_json(ledger)
        require(type(admissions) is dict and len(admissions) <= 64, "invalid admission ledger")
        for key, value in admissions.items():
            require(re.fullmatch(r"blood/[0-9]+\.[0-9]+\.[0-9]+/[0-9a-f]{64}", key),
                    "invalid compiler admission key")
            digest(value)
        manifest, files, dirs = archive_manifest(archive, version, expected_name, archive_sha, deadline)
        manifest_bytes = encoded(manifest)
        manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
        require(admissions.get(f"blood/{version}/{archive_sha}") == manifest_sha,
                "compiler lacks exact verified archive admission")
        parts = ["toolchains", "blood", version, PLATFORM, archive_sha]
        target = root.joinpath(*parts)
        with descend(parent, parts[:-1], identity["mount"]) as version_fd, os.scandir(version_fd) as entries:
            for count, entry in enumerate(entries):
                deadline.check()
                require(count < MAX_FILES and not entry.name.startswith(".blood-stage."),
                        "interrupted or oversized managed compiler namespace")
        with descend(parent, parts, identity["mount"]) as compiler:
            compiler_identity = private.identity(os.fstat(compiler))
            verify_tree(compiler, files, dirs, identity["mount"], deadline, version, manifest_bytes)
            with descend(parent, parts, identity["mount"]) as current:
                require(private.identity(os.fstat(current)) == compiler_identity,
                        "managed compiler directory replaced")
        authority(parent, root, held, identity, marker)
        require(bounded_read(parent, "toolchain-admissions.json", mount=identity["mount"]) == ledger,
                "compiler admission ledger changed")
        deadline.check()
        return dict(schema=1, status="verified-observation", version=version, platform=PLATFORM_ID,
                    archive_sha256=archive_sha, manifest_sha256=manifest_sha,
                    compiler=str(target / "blood"), std_store=str(target / "std-store"),
                    skill=str(target / "share/skill"), execution_lease=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True)
    parser.add_argument("--version", required=True)
    args = parser.parse_args(argv)
    try:
        supported()
        require(os.environ.get("HOME"), "canonical HOME required")
        # Reject path normalization rather than resolving a symlink or alias.
        require(str(Path(args.archive)) == args.archive and Path(args.archive).is_absolute(),
                "canonical absolute archive path required")
        home = os.environ["HOME"]
        require(str(Path(home)) == home, "canonical HOME required")
        result = resolve(home, args.archive, args.version)
    except (ValueError, OSError, UnicodeError, tarfile.TarError, RuntimeError) as error:
        # Avoid printing arbitrary path contents or archive data in a failure.
        print(f"managed Blood resolution held ({type(error).__name__})", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
