"""Local receipts for a pinned upstream tool set. No cache paths come from JSON."""
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import stat
import subprocess
import sys

BIN = Path(".build/blood-bin")
RECEIPT = Path(".build/utilities.json")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def identity(backend):
    files = ["bin/build-blood-tools", "lib/tool_cache.py", "core/SHA256SUMS",
             "environments/verify-blood-cli.sh"]
    if backend == "stack":
        files.extend(["tools.js", "build/blood.js", "build/clang.js", "thorn.lock"])
    key = [backend, platform.system(), platform.machine(), platform.release(),
           [os.environ.get(k) for k in ("BLOOD_CPU", "BLOOD_CC", "CC", "SDKROOT",
                                        "MACOSX_DEPLOYMENT_TARGET", "DEVELOPER_DIR",
                                        "BLOOD_STD_STORE", "CPATH", "LIBRARY_PATH",
                                        "SOURCE_DATE_EPOCH")]]
    for cmd in ("blood", "thorn" if backend == "stack" else os.getenv("BLOOD_CC") or "clang"):
        exe = shutil.which(cmd)
        if not exe:
            sys.exit(f"Missing {cmd}")
        key.append(subprocess.check_output([exe, "--version"]).decode())
        if cmd == "blood":
            # The verified compiler may be extracted at a new temporary path on every run.
            files.append(exe)
        else:
            st = os.stat(exe)
            key.append([str(Path(exe).resolve()), st.st_size, st.st_mtime_ns, st.st_ctime_ns])
    key.extend(digest(Path(name)) for name in files)
    return hashlib.sha256(json.dumps(key).encode()).hexdigest()


def regular(path):
    if not path.exists() and not path.is_symlink():
        return False
    s = path.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid() or s.st_nlink != 1:
        sys.exit(f"Unsafe tool output: {path}")
    return True


def record(path):
    if not regular(path):
        return None
    mode = stat.S_IMODE(path.stat().st_mode)
    if not mode & 0o100 or mode & 0o7022:
        return None
    return [mode, digest(path)]


def stale(key, names):
    previous = {}
    if (regular(RECEIPT) and not RECEIPT.stat().st_mode & 0o022
            and RECEIPT.stat().st_size <= 65536):
        try:
            previous = json.loads(RECEIPT.read_bytes())
        except (ValueError, RecursionError):
            pass
    marker = BIN / ".blood-version"
    if (not regular(marker) or marker.stat().st_mode & 0o022
            or not isinstance(previous, dict) or previous.get("key") != key or
            previous.get("version") != digest(marker)):
        previous = {}
    for name in names:
        actual = record(BIN / name)
        if not actual or previous.get(name) != actual:
            print(name)


def save(key, stage, names):
    entries = {name: record(stage / name) for name in names}
    if not all(entries.values()):
        sys.exit("Expected an executable for each utility")
    entries.update(key=key, version=digest(stage / ".blood-version"))
    (stage / "receipt").write_text(json.dumps(entries, sort_keys=True) + "\n")


if __name__ == "__main__":
    op, arg, *args = sys.argv[1:]
    if op == "key":
        print(identity(arg))
    elif op == "stale":
        stale(arg, args)
    elif op == "save":
        save(arg, Path(args[0]), args[1:])
    else:
        sys.exit("Unknown receipt operation")
