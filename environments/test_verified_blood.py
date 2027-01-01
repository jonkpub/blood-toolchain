"""Only synthetic compiler files, self-pinned by this test under a private home."""
import fcntl
import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
import verified_blood as command


@unittest.skipUnless(sys.platform == "darwin" and os.uname().machine == "arm64", "Apple Silicon")
class ExternalTree(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.tree = self.base / "toolchains/v1.2.3"
        self.archive = self.base / "blood-1.2.3-macos-arm64.tar.gz"
        self.files = {"blood": b"#!/bin/sh\nexit 17\n", "blood-dev": b"developer",
                      "std-store/sysroot.k2": b"standard library", "share/skill/.version": b"1.2.3\n",
                      "share/skill/SKILL.md": b"matching guide"}
        with tarfile.open(self.archive, "w:gz") as archive:
            for name, data in self.files.items():
                item = tarfile.TarInfo(name)
                item.size = len(data)
                item.mode = 0o755 if name.startswith("blood") else 0o644
                archive.addfile(item, io.BytesIO(data))
                path = self.tree / name
                path.parent.mkdir(exist_ok=True, parents=True)
                path.write_bytes(data)
                path.chmod(item.mode & ~0o222)
        self.sha = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        (self.base / "core").mkdir()
        (self.base / "core/SHA256SUMS").write_text(f"{self.sha}  {self.archive.name}\n")

    def call(self, argv=("blood",), version="1.2.3"):
        return command.run(str(self.tree), str(self.archive), version, argv, provider_root=self.base)

    def test_child_gets_verified_pair_and_inherits_shared_lock(self):
        code = """
import fcntl, os, sys, shutil
root = sys.argv[1]
assert os.environ['BLOOD_TOOLCHAIN'] == 'local'
assert os.environ['BLOOD_STD_STORE'] == root + '/std-store'
assert os.environ['BLOOD_VERIFIED_COMPILER'] == shutil.which('blood') == root + '/blood'
assert os.environ['BLOOD_VERIFIED_VERSION'] == '1.2.3'
assert os.environ['BLOOD_VERIFIED_ARCHIVE_SHA256'] == sys.argv[2]
fd = os.open(root, os.O_RDONLY)
try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    sys.exit(0)
sys.exit(1)
"""
        with patch.dict(os.environ, BLOOD_TOOLCHAIN="other", BLOOD_STD_STORE="/missing"):
            self.assertEqual(self.call([sys.executable, "-I", "-B", "-c", code,
                                        str(self.tree), self.sha]), 0)
        self.assertEqual(self.call(), 17)
        self.assertEqual({str(p.relative_to(self.tree)) for p in self.tree.rglob("*") if p.is_file()},
                         set(self.files))
        with command.private.directory(str(self.tree)) as fd:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_refuse_wrong_pin_archive_and_std_without_exec(self):
        with patch.object(command.subprocess, "run", side_effect=AssertionError("unexpected exec")):
            with self.assertRaises(ValueError):
                self.call(version="1.2.4")
            path = self.tree / "std-store/sysroot.k2"
            path.chmod(0o644)
            path.write_bytes(b"replacement")
            with self.assertRaisesRegex(ValueError, "metadata|bytes"):
                self.call()
            self.archive.write_bytes(b"untrusted")
            with self.assertRaisesRegex(ValueError, "digest"):
                self.call()

    def test_reject_unknown_file_symlink_and_hardlink(self):
        with patch.object(command.subprocess, "run", side_effect=AssertionError("unexpected exec")):
            candidate = self.tree / "toolchain.json"
            candidate.write_bytes(b"no authority")
            with self.assertRaisesRegex(ValueError, "unknown"):
                self.call()
            candidate.unlink()
            path = self.tree / "blood-dev"
            saved = self.base / "saved"
            path.rename(saved)
            path.symlink_to(saved)
            with self.assertRaises((OSError, ValueError)):
                self.call()
            path.unlink()
            os.link(saved, path)
            with self.assertRaises((OSError, ValueError)):
                self.call()

    def test_hold_writer_and_detect_swap_during_command(self):
        with command.private.directory(str(self.tree)) as fd:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                self.call()

        def swap(*args, **kwargs):
            p = self.tree / "blood"
            original = p.read_bytes()
            p.rename(self.base / "old")
            p.write_bytes(original)
            p.chmod(0o555)
            return subprocess.CompletedProcess([], 0)

        with patch.object(command.subprocess, "run", side_effect=swap):
            with self.assertRaisesRegex(ValueError, "changed during execution"):
                self.call()

    def test_root_replacement_and_noncanonical_paths(self):
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            with command.verified(str(self.tree) + ":test", str(self.archive), "1.2.3",
                                  provider_root=self.base):
                self.fail("ambiguous executable search path accepted")
        with self.assertRaisesRegex(ValueError, "replaced"):
            with command.verified(str(self.tree), str(self.archive), "1.2.3", provider_root=self.base):
                self.tree.rename(self.base / "saved")
                self.tree.mkdir()
        with self.assertRaises(ValueError):
            with command.verified(str(self.tree) + "/..", str(self.archive), "1.2.3",
                                  provider_root=self.base):
                self.fail("noncanonical tree accepted")


class ShellTests(unittest.TestCase):
    def test_verified_failure_never_uses_path_or_installer(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            marker = home / "unexpected"
            for tool in ("blood", "curl", "tar"):
                path = home / tool
                path.write_text('#!/bin/sh\ntouch "$HOME/unexpected"\n')
                path.chmod(0o755)
            result = subprocess.run([ROOT / "bin/with-blood", "--verified", "--version", "1.2.3",
                "--archive", home / "missing", "--toolchain", home / "missing", "--", "blood"],
                env=dict(HOME=str(home), PATH=str(home) + ":" + os.environ["PATH"]),
                capture_output=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
