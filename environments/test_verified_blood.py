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

    def call(self, argv=("blood",), version="1.2.3", index=None):
        return command.run(str(self.tree), str(self.archive), version, argv,
                           provider_root=self.base, index=index)

    def make_index(self):
        command.MacArchive.protect()
        manifest = command.manifest(str(self.archive), "1.2.3", self.base)
        raw = command.provider.encoded(manifest[0])
        path = self.base / "archive.json"
        path.write_bytes(raw)
        path.chmod(0o600)
        return str(path), hashlib.sha256(raw).hexdigest(), manifest

    def test_index_reuses_only_expansion_and_keeps_both_tree_checks(self):
        index, sha, expected = self.make_index()
        with patch.dict(command.INDEX_PINS, {self.sha: sha}), \
             patch.object(tarfile, "open", side_effect=AssertionError("decompressed again")), \
             patch.object(command.provider, "verify_tree", wraps=command.provider.verify_tree) as verify:
            self.assertEqual(command.manifest(str(self.archive), "1.2.3", self.base, index), expected)
            self.assertEqual(self.call(index=index), 17)
            self.assertEqual(verify.call_count, 2)

    def test_print_index_is_separate_from_execution(self):
        index, _, _ = self.make_index()
        args = ["--version", "1.2.3", "--archive", str(self.archive), "--print-index"]
        with patch.object(command.provider, "ROOT", self.base), \
             patch.object(command.subprocess, "run", side_effect=AssertionError("executed")), \
             patch.object(sys, "stdout", io.TextIOWrapper(io.BytesIO())) as out, \
             patch.object(sys, "stderr", io.StringIO()):
            self.assertEqual(command.main(args), 0)
            self.assertEqual(out.buffer.getvalue(), Path(index).read_bytes())
            for extra in (["--toolchain", str(self.tree)], ["--", "blood"], ["--index", index]):
                with self.assertRaises(SystemExit) as error:
                    command.main(args + extra)
                self.assertEqual(error.exception.code, 2)

    def test_index_is_bound_to_the_exact_release_identity(self):
        index, _, _ = self.make_index()
        wrong = Path(index).read_bytes().replace(b'"1.2.3"', b'"1.2.4"')
        Path(index).write_bytes(wrong)
        with patch.dict(command.INDEX_PINS, {self.sha: hashlib.sha256(wrong).hexdigest()}), \
             patch.object(command.subprocess, "run", side_effect=AssertionError("executed")):
            with self.assertRaisesRegex(ValueError, "wrong index identity"):
                self.call(index=index)

    def test_index_cannot_authorize_unpinned_or_changed_inputs(self):
        index, sha, _ = self.make_index()
        with patch.object(command.subprocess, "run", side_effect=AssertionError("executed")):
            with self.assertRaisesRegex(ValueError, "no reviewed index"):
                self.call(index=index)
            with patch.dict(command.INDEX_PINS, {self.sha: sha}):
                path = Path(index)
                original = path.read_bytes()
                path.write_bytes(original + b" ")
                with self.assertRaisesRegex(ValueError, "index digest"):
                    self.call(index=index)
                path.write_bytes(original)
                self.archive.write_bytes(b"altered")
                with self.assertRaisesRegex(ValueError, "archive digest"):
                    self.call(index=index)

    def test_index_rejects_nonprivate_or_linked_metadata(self):
        index, sha, _ = self.make_index()
        path = Path(index)
        with patch.dict(command.INDEX_PINS, {self.sha: sha}), \
             patch.object(command.subprocess, "run", side_effect=AssertionError("executed")):
            path.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "unsafe"):
                self.call(index=index)
            path.chmod(0o600)
            alias = self.base / "alias"
            alias.symlink_to(path)
            with self.assertRaises((ValueError, OSError)):
                self.call(index=str(alias))
            os.link(path, self.base / "second")
            with self.assertRaises(ValueError):
                self.call(index=index)

    def test_index_cannot_hide_compiler_change_during_exec(self):
        index, sha, _ = self.make_index()

        def mutate(*args, **kwargs):
            path = self.tree / "std-store/sysroot.k2"
            path.chmod(0o644)
            path.write_bytes(b"x" * path.stat().st_size)
            return subprocess.CompletedProcess([], 0)

        with patch.dict(command.INDEX_PINS, {self.sha: sha}), \
             patch.object(command.subprocess, "run", side_effect=mutate):
            with self.assertRaisesRegex(ValueError, "bytes differ"):
                self.call(index=index)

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
