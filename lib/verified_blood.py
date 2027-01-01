"""Read lease on an existing external compiler. No installer or store writes."""
import argparse
import contextlib
import ctypes
import fcntl
import os
from pathlib import Path
import struct
import subprocess
import sys
import tarfile

import managed_blood as provider
import private_files as private

require = provider.require


class MacArchive:
    platform = "macos-arm64"
    platform_id = {"os": "darwin", "arch": "arm64", "abi": "darwin"}

    @staticmethod
    def protect():
        require(sys.platform == "darwin" and os.uname().machine == "arm64", "unsupported host")
        lib = ctypes.CDLL(None)
        # IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES, PROCESS, OFF
        require(lib.setiopolicy_np(3, 0, 1) == 0 and lib.getiopolicy_np(3, 0) == 1,
                "no verified no-materialization policy")

    @staticmethod
    def mount_id(fd):
        # Darwin <sys/attr.h>: VOL_INFO | MOUNTFLAGS | FSTYPENAME.
        # Only use this descriptor's device for this one live verification.
        lib = ctypes.CDLL(None)
        attrs = struct.pack("=HHIIIII", 5, 0, 0, 0x80104000, 0, 0, 0)
        result = ctypes.create_string_buffer(64)
        require(lib.getiopolicy_np(3, 0) == 1 and
                lib.fgetattrlist(fd, attrs, result, len(result), 0) == 0,
                "archive volume unknown")
        size, flags, offset, length = struct.unpack_from("=IIiI", result)
        require(16 <= size <= len(result) and flags & 0x1000 and 8 <= offset <= size-8-length
                and result.raw[8+offset:8+offset+length] == b"apfs\0", "expected local APFS")
        return os.fstat(fd).st_dev

    @staticmethod
    def check_input(directory, name):
        # private.directory/regular walk canonical components with O_NOFOLLOW;
        # the native no-hydration policy is in this process, including parents.
        private.parts(str(directory / name))


def check_path(root, held):
    with private.directory(str(root)) as current:
        require(private.identity(os.fstat(held)) == private.identity(os.fstat(current)),
                "shared compiler replaced")


@contextlib.contextmanager
def verified(root, archive, version, *, provider_root=provider.ROOT):
    MacArchive.protect()
    for path in (root, archive):
        private.parts(path)
    require(os.pathsep not in root, "ambiguous toolchain PATH entry")
    root, archive = Path(root), Path(archive)
    require(not archive.is_relative_to(root), "archive inside toolchain")
    deadline = provider.Deadline()
    name, sha = provider.pin(version, root=provider_root, host=MacArchive)
    _, files, dirs = provider.archive_manifest(archive, version, name, sha, deadline, host=MacArchive)
    with private.directory(str(root)) as held:
        mount = MacArchive.mount_id(held)
        fcntl.flock(held, fcntl.LOCK_SH | fcntl.LOCK_NB)

        def verify():
            check_path(root, held)
            identities = provider.verify_tree(held, files, dirs, mount, provider.Deadline(),
                                              version, None, host=MacArchive)
            check_path(root, held)
            return identities

        original = verify()
        try:
            yield held, root, sha
        finally:
            require(verify() == original, "shared compiler changed during execution")


def run(root, archive, version, command, *, provider_root=provider.ROOT):
    require(command, "expected a foreground command")
    with verified(root, archive, version, provider_root=provider_root) as (held, tree, sha):
        env = os.environ.copy()
        env.update(PATH=str(tree) + os.pathsep + env.get("PATH", os.defpath),
                   BLOOD_TOOLCHAIN="local", BLOOD_STD_STORE=str(tree / "std-store"),
                   BLOOD_VERIFIED_COMPILER=str(tree / "blood"),
                   BLOOD_VERIFIED_VERSION=version, BLOOD_VERIFIED_ARCHIVE_SHA256=sha)
        # The caller's governor owns the session. Inherit the shared pin
        # across exec as well as holding it in this process through wait.
        result = subprocess.run(command, env=env, pass_fds=(held,))
        return result.returncode if result.returncode >= 0 else 128 - result.returncode


def main(argv):
    parser = argparse.ArgumentParser(prog="with-blood --verified", description=__doc__,
                                     allow_abbrev=False)
    parser.add_argument("--version", required=True)
    parser.add_argument("--archive", required=True)
    parser.add_argument("--toolchain", required=True)
    if "--" not in argv:
        parser.error("expected -- COMMAND [ARGS...]")
    sep = argv.index("--")
    args = parser.parse_args(argv[:sep])
    try:
        return run(args.toolchain, args.archive, args.version, argv[sep+1:])
    except (OSError, ValueError, tarfile.TarError, EOFError, RuntimeError) as exc:
        print(f"Verified Blood launch held ({type(exc).__name__})", file=sys.stderr)
        return 1
