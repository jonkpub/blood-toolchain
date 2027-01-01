"""Read lease on an existing external compiler. No installer or store writes."""
import argparse
import contextlib
import ctypes
import fcntl
import hashlib
import os
from pathlib import Path
import struct
import subprocess
import sys
import tarfile

import managed_blood as provider
import private_files as private

require = provider.require

# SHA-256 of an official archive -> SHA-256 of its canonical --print-index
# output. These are provider pins; no file or flag can supply the second
# digest. A new release works without an index until this pair is reviewed.
INDEX_PINS = {
    "67037f4b13d6e8eacfd9f320dac2a02f9f6fe393263bed06d02ba281db2d9ee1":
        "18e21b8e647674af03a0ec87b5894c3927316ab1a598c995e72c13a08fc45ce7",
}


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


def manifest(archive, version, provider_root, index=None):
    """Always hash the complete archive. Only a pinned index can replace inflation."""
    private.parts(archive)
    archive = Path(archive)
    deadline = provider.Deadline()
    name, sha = provider.pin(version, root=provider_root, host=MacArchive)
    if index is None:
        return provider.archive_manifest(archive, version, name, sha, deadline, host=MacArchive)

    require(sha in INDEX_PINS, "no reviewed index for this archive")
    private.parts(index)
    index = Path(index)
    with provider.checked_archive(archive, name, sha, deadline, host=MacArchive):
        with private.directory(str(index.parent)) as parent:
            raw = provider.bounded_read(parent, index.name, mount=MacArchive.mount_id(parent),
                                        host=MacArchive)
        require(hashlib.sha256(raw).hexdigest() == INDEX_PINS[sha], "index digest mismatch")
        # Decode only authenticated bytes. The constructor checked the paths,
        # types, modes, required entries and archive limits before encoding.
        data = provider.strict_json(raw)
        require(data["schema"] == 1 and data["name"] == "blood" and data["archive_sha256"] == sha
                and data["version"] == version and data["platform"] == MacArchive.platform_id,
                "wrong index identity")
        files = {item["path"]: item for item in data["files"]}
        dirs = {str(parent) for path in files for parent in Path(path).parents if parent.parts}
        deadline.check()
        return data, files, dirs


@contextlib.contextmanager
def verified(root, archive, version, *, provider_root=provider.ROOT, index=None):
    MacArchive.protect()
    private.parts(root)
    require(os.pathsep not in root, "ambiguous toolchain PATH entry")
    root = Path(root)
    require(not Path(archive).is_relative_to(root), "archive inside toolchain")
    require(index is None or not Path(index).is_relative_to(root), "index inside toolchain")
    data, files, dirs = manifest(archive, version, provider_root, index)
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
            yield held, root, data["archive_sha256"]
        finally:
            require(verify() == original, "shared compiler changed during execution")


def run(root, archive, version, command, *, provider_root=provider.ROOT, index=None):
    require(command, "expected a foreground command")
    with verified(root, archive, version, provider_root=provider_root, index=index) as (held, tree, sha):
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
    parser.add_argument("--toolchain")
    parser.add_argument("--index", help="private index pinned by this provider for the archive")
    parser.add_argument("--print-index", action="store_true",
                        help="emit the fully verified archive manifest and exit without executing")
    sep = argv.index("--") if "--" in argv else len(argv)
    args = parser.parse_args(argv[:sep])
    try:
        if args.print_index:
            if args.toolchain is not None or args.index is not None or sep != len(argv):
                parser.error("--print-index takes only --version and --archive")
            MacArchive.protect()
            data, _, _ = manifest(args.archive, args.version, provider.ROOT)
            sys.stdout.buffer.write(provider.encoded(data))
            return 0
        if not args.toolchain or not argv[sep+1:]:
            parser.error("expected --toolchain DIR -- COMMAND [ARGS...]")
        return run(args.toolchain, args.archive, args.version, argv[sep+1:], index=args.index)
    except (OSError, ValueError, tarfile.TarError, EOFError, RuntimeError) as exc:
        print(f"Verified Blood launch held ({type(exc).__name__})", file=sys.stderr)
        return 1
