#!/usr/bin/env python3
"""Linux-only Git admission, bounded scans and process limits for migration candidates."""
from dataclasses import asdict, dataclass
import os
from pathlib import Path
import re
import selectors
import signal
import stat
import subprocess
import sys
import time

# Never resolve this module or import the path-walking backend on Darwin.
# The CLI accepts automatic Git inspection on Linux only.
private = None
if sys.platform.startswith("linux"):
    sys.path.insert(0, os.path.dirname(__file__))
    import private_files as private

MIB = 1024**2
MAX_ENTRIES = 200_000
SCAN_SECONDS = 5
MAX_DEPTH = 64
LOCAL_FS = {"ext2", "ext3", "ext4", "xfs", "btrfs", "tmpfs", "ramfs",
            "overlay", "zfs", "f2fs", "bcachefs"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def canonical(path, *, existing=False, anchor=None, mounts=None):
    # POSIX lexical validation plus no-follow traversal of admitted Linux
    # directories. Do not resolve a symlink even to discover its destination.
    raw = os.fspath(path)
    private.parts(raw)
    p = Path(raw)
    require(str(p) == raw, "expected a canonical absolute path")
    root_mount = admitted_mount(p, anchor or p, mounts if mounts is not None else mount_table())
    try:
        with private.directory(raw, missing=not existing) as fd:
            if fd is not None:
                require(mount_id(fd) == root_mount, "directory mount changed")
    except OSError:
        raise ValueError("unsafe or inaccessible directory held") from None
    return p


def under(path, parent):
    return path == parent or parent in path.parents


@dataclass
class Inventory:
    exists: object = None
    complete: bool = True
    allocated: int = 0
    logical: int = 0
    entries: int = 0
    symlinks: int = 0
    linked: int = 0
    held: int = 0
    reason: str = ""


class Budget:
    def __init__(self, entries=MAX_ENTRIES, seconds=SCAN_SECONDS):
        self.remaining = entries
        self.deadline = time.monotonic() + seconds

    def check(self):
        require(time.monotonic() < self.deadline, "global scan deadline reached")
        require(self.remaining > 0, "global scan entry limit reached")

    def take(self):
        self.check()
        self.remaining -= 1

    def timeout(self):
        self.check()
        return max(0.001, self.deadline - time.monotonic())


def mount_table():
    """Read only Linux kernel mount metadata, never cloud/provider content."""
    require(sys.platform.startswith("linux"), "mount identity unavailable")
    with open("/proc/self/mountinfo", "r", encoding="ascii", errors="strict") as file:
        data = file.read(1024 * 1024 + 1)
    require(len(data) <= 1024 * 1024, "mount table limit reached")
    rows = []
    for line in data.splitlines():
        left, right = line.split(" - ", 1)
        fields, fs = left.split(), right.split()[0]
        path = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])
        rows.append((Path(path), int(fields[0]), fs))
    return rows


def admitted_mount(path, anchor, mounts):
    require(under(path, anchor), "inventory outside admitted root")
    def lookup(p):
        matches = [(m, ident, fs) for m, ident, fs in mounts if under(p, m)]
        require(bool(matches), "mount identity unavailable")
        depth = max(len(m.parts) for m, _, _ in matches)
        best = [(ident, fs) for m, ident, fs in matches if len(m.parts) == depth]
        require(len(best) == 1 and best[0][1] in LOCAL_FS, "unknown or provider mount held")
        return best[0][0]
    require(all(fs in LOCAL_FS for point, _, fs in mounts if under(path, point)),
            "unknown or provider mount ancestor held")
    root_mount = lookup(anchor)
    require(lookup(path) == root_mount, "nested mount held")
    return root_mount


def mount_id(fd):
    with open(f"/proc/self/fdinfo/{fd}", "r", encoding="ascii") as file:
        for line in file:
            if line.startswith("mnt_id:"):
                return int(line.split()[1])
    raise ValueError("descriptor mount identity unavailable")


def signature(st):
    return (st.st_dev, st.st_ino, st.st_mode, st.st_uid, st.st_nlink,
            st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def inventory(path, *, anchor=None, skip=(), max_entries=MAX_ENTRIES,
              budget=None, mounts=None):
    """Bounded descriptor metadata scan; never follow links or read file contents.

    Count unique inode allocation for this one tree; no claim of reclaimable
    bytes or aggregation across hardlinked/shared-block trees.
    """
    result = Inventory()
    seen = set()
    budget = budget or Budget(max_entries)

    def hold(reason):
        result.complete = False
        result.held += 1
        if not result.reason:
            result.reason = reason

    def add(st):
        identity = private.identity(st)
        if identity not in seen:
            seen.add(identity)
            result.allocated += st.st_blocks * 512
            result.logical += st.st_size

    def walk(fd, root_device, root_mount, lexical, mounted, top=False, depth=0):
        if depth > MAX_DEPTH:
            hold("directory depth limit reached")
            return
        before = os.fstat(fd)
        add(before)
        with os.scandir(fd) as entries:
            for entry in entries:
                try:
                    budget.take()
                except ValueError as exc:
                    hold(str(exc))
                    return
                name = entry.name
                if top and name in skip:
                    continue
                result.entries += 1
                child_path = lexical / name
                if child_path in mounted:
                    hold("nested mount held before metadata probe")
                    continue
                try:
                    st = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    if st.st_dev != root_device:
                        hold("different filesystem held")
                    elif stat.S_ISLNK(st.st_mode):
                        result.symlinks += 1
                        hold("symlink held")
                    elif st.st_uid != private.UID or st.st_mode & 0o022:
                        hold("unexpected owner or writable entry held")
                    elif stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode):
                        is_dir = stat.S_ISDIR(st.st_mode)
                        # Linux O_PATH obtains an inode descriptor without opening
                        # file contents or accidentally opening a swapped device.
                        flags = private.DIR if is_dir else (os.O_PATH | os.O_NOFOLLOW)
                        child = os.open(name, flags, dir_fd=fd)
                        try:
                            opened = os.fstat(child)
                            if signature(opened) != signature(st):
                                hold("entry changed before opening")
                                continue
                            if mount_id(child) != root_mount:
                                hold("nested mount held")
                                continue
                            if is_dir:
                                private.verify_dir(child, destination=True)
                                walk(child, root_device, root_mount, child_path, mounted,
                                     depth=depth + 1)
                            else:
                                add(opened)
                                if opened.st_nlink > 1:
                                    result.linked += 1
                                    hold("hardlink held")
                            if (signature(os.fstat(child)) != signature(opened)
                                    or signature(os.stat(name, dir_fd=fd, follow_symlinks=False))
                                    != signature(opened)):
                                hold("entry changed during scan")
                        finally:
                            os.close(child)
                    else:
                        hold("special file held")
                except (OSError, ValueError):
                    hold("unsafe or changing entry held")
        if signature(os.fstat(fd)) != signature(before):
            hold("directory changed during scan")

    try:
        require(private is not None and sys.platform.startswith("linux"),
                "non-Linux filesystem scan held")
        budget.check()
        path = Path(path)
        mounts = mounts if mounts is not None else mount_table()
        root_mount = admitted_mount(path, anchor or path.parent, mounts)
        mounted = {point for point, ident, _ in mounts if ident != root_mount and under(point, path)}
        with private.directory(str(path), missing=True) as fd:
            if fd is None:
                result.exists = False
            else:
                result.exists = True
                require(mount_id(fd) == root_mount, "root mount changed")
                before = os.fstat(fd)
                walk(fd, before.st_dev, root_mount, path, mounted, top=True)
                if signature(os.fstat(fd)) != signature(before):
                    hold("root changed during scan")
                budget.check()
                with private.directory(str(path)) as current:
                    if (signature(os.fstat(current)) != signature(before)
                            or mount_id(current) != root_mount):
                        hold("root identity changed during scan")
    except (OSError, ValueError) as exc:
        # Never include filesystem errors that can contain private entry names.
        hold(str(exc) if isinstance(exc, ValueError) else "unsafe or inaccessible root held")
    if result.exists is None:
        result.allocated = result.logical = result.entries = None
        result.symlinks = result.linked = None
    return asdict(result)


def local_git(source, budget, mounts):
    """Admit only ordinary, fully local .git directories; hold linked/partial stores."""
    gitdir = source / ".git"
    scan = inventory(gitdir, anchor=source, budget=budget, mounts=mounts)
    require(scan["exists"] is True and scan["complete"],
            "Git directory absent, linked, unsafe or incomplete")
    with private.directory(str(gitdir)) as fd:
        for name in ("commondir", "gitdir", "config.worktree"):
            require(not private.exists(fd, name), "linked Git metadata held")
        require(private.exists(fd, "HEAD"), "exact Git checkout required")
        with private.regular(fd, "HEAD"):
            pass
        with private.regular(fd, "config") as config:
            require(os.fstat(config).st_size <= 65536, "Git config limit reached")
    with private.directory(str(gitdir / "objects")):
        pass
    with private.directory(str(gitdir / "objects/info"), missing=True) as fd:
        if fd is not None:
            for name in ("alternates", "http-alternates"):
                require(not private.exists(fd, name), "Git alternate objects held")
    with private.directory(str(gitdir / "objects/pack"), missing=True) as fd:
        if fd is not None:
            with os.scandir(fd) as entries:
                for entry in entries:
                    budget.take()
                    require(not entry.name.endswith(".promisor"), "Git promisor pack held")
    return gitdir


def git_identity(gitdir):
    values = []
    for target in (gitdir, gitdir / "objects", gitdir / "objects/pack",
                   gitdir / "objects/info"):
        with private.directory(str(target), missing=True) as fd:
            values.append(None if fd is None else (signature(os.fstat(fd)), mount_id(fd)))
    with private.directory(str(gitdir)) as fd:
        for name in ("HEAD", "config", "packed-refs"):
            if private.exists(fd, name):
                with private.regular(fd, name) as file:
                    values.append(signature(os.fstat(file)))
            else:
                values.append(None)
    return tuple(values)


def bounded_command(command, *, env, timeout, stdout_limit, stderr_limit=64 * 1024):
    """Bound each pipe while reading; stop and reap the local child on failure.

    Never return stderr or failed output: even a local Git error may contain
    private path or configuration text. The caller supplies an isolated env.
    """
    require(timeout > 0 and stdout_limit > 0 and stderr_limit > 0,
            "invalid subprocess limits")
    deadline = time.monotonic() + timeout
    proc = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            start_new_session=True)
    completed = False
    try:
        stdout = bytearray()
        stderr = bytearray()
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ, (stdout, stdout_limit))
            selector.register(proc.stderr, selectors.EVENT_READ, (stderr, stderr_limit))
            while selector.get_map():
                remaining = deadline - time.monotonic()
                require(remaining > 0, "local Git subprocess deadline reached")
                events = selector.select(remaining)
                require(bool(events), "local Git subprocess deadline reached")
                for key, _ in events:
                    data, limit = key.data
                    chunk = os.read(key.fd, min(65536, limit - len(data) + 1))
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    require(len(data) + len(chunk) <= limit, "local Git output limit reached")
                    data.extend(chunk)
        remaining = deadline - time.monotonic()
        require(remaining > 0, "local Git subprocess deadline reached")
        try:
            code = proc.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            raise ValueError("local Git subprocess deadline reached") from None
        completed = True
        require(code == 0, f"local subprocess failed (exit {code})")
        return bytes(stdout)
    finally:
        try:
            if not completed:
                # Isolated process group, not the caller's session. Kill before
                # reaping: the original PID must remain reserved even if a
                # descendant holds a pipe after its parent exits.
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    # A kernel-stalled child cannot be guaranteed to reap.
                    # SIGKILL is pending; hold rather than wait indefinitely.
                    raise ValueError("local Git subprocess cleanup held") from None
        finally:
            proc.stdout.close()
            proc.stderr.close()
