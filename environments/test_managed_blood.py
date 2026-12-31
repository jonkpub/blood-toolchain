"""Read-only resolver fixtures, no real installation or secret data."""
import fcntl
import hashlib
import io
import json
import os
import re
import shutil
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
import managed_blood as m


@unittest.skipUnless(sys.platform == "linux" and m.platform.machine() == "x86_64"
                     and m.platform.libc_ver()[0] == "glibc", "Linux glibc fixture")
class ManagedResolver(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.version = "0.0.28"
        self.provider = self.home / "provider"
        (self.provider / "core").mkdir(parents=True)
        self.archive = self.home / "blood-0.0.28-linux-x86_64.tar.gz"
        self.files = {
            "blood": b"synthetic compiler",
            "blood-dev": b"synthetic developer",
            "std-store/sysroot.k2": b"synthetic std",
            "share/skill/.version": b"0.0.28\n",
            "share/skill/SKILL.md": b"synthetic instructions",
        }
        with tarfile.open(self.archive, "w:gz") as tar:
            for name, data in self.files.items():
                member = tarfile.TarInfo(name)
                member.size = len(data)
                member.mode = 0o755 if name in ("blood", "blood-dev") else 0o644
                tar.addfile(member, io.BytesIO(data))
        self.sha = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        (self.provider / "core/SHA256SUMS").write_text(f"{self.sha}  {self.archive.name}\n")
        self.root = self.home / ".local/opt/workstation"
        self.root.mkdir(parents=True, mode=0o700)
        lock = self.root / ".generation.lock"
        lock.touch(mode=0o600)
        with m.private.directory(str(self.root)) as parent, m.private.regular(parent, lock.name) as fd:
            identity = m.root_binding(parent)
            marker = identity | {"profile": "desktop", "lock": m.lock_binding(fd)}
        self.write_private(self.root / ".workstation-generation-store", m.encoded(marker))
        self.write_private(self.root / "active.json", m.encoded(dict(schema=1, active=None, previous=None)))
        self.target = self.root / "toolchains/blood" / self.version / m.PLATFORM / self.sha
        self.target.mkdir(parents=True)
        records = []
        for name, data in self.files.items():
            path = self.target / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            mode = 0o755 if name in ("blood", "blood-dev") else 0o644
            path.chmod(mode)
            records.append(dict(path=name, sha256=hashlib.sha256(data).hexdigest(), mode=mode, size=len(data)))
        self.manifest = m.encoded(dict(schema=1, name="blood", version=self.version, archive_sha256=self.sha,
                                      platform=m.PLATFORM_ID, files=sorted(records, key=lambda item: item["path"])))
        self.write_private(self.target / "toolchain.json", self.manifest)
        self.manifest_sha = hashlib.sha256(self.manifest).hexdigest()
        self.ledger = self.root / "toolchain-admissions.json"
        self.write_private(self.ledger, m.encoded({f"blood/{self.version}/{self.sha}": self.manifest_sha}))

    def write_private(self, path, data):
        path.write_bytes(data)
        path.chmod(0o600)

    def resolve(self, **overrides):
        return m.resolve(**({"home": self.home, "archive": self.archive, "version": self.version,
                            "provider_root": self.provider} | overrides))

    def test_exact_resolution_is_read_only(self):
        def snapshot():
            return {str(p.relative_to(self.root)): (p.stat().st_ino, p.stat().st_mtime_ns,
                    hashlib.sha256(p.read_bytes()).hexdigest()) for p in self.root.rglob("*") if p.is_file()}
        before = snapshot()
        result = self.resolve()
        self.assertEqual(result["compiler"], str(self.target / "blood"))
        self.assertEqual(result["std_store"], str(self.target / "std-store"))
        self.assertEqual(result["skill"], str(self.target / "share/skill"))
        self.assertEqual(result["manifest_sha256"], self.manifest_sha)
        self.assertFalse(result["execution_lease"])
        self.assertEqual(snapshot(), before)

    def test_wrong_version_or_archive_path_holds(self):
        with self.assertRaisesRegex(ValueError, "not pinned"):
            self.resolve(version="0.0.29")
        other = self.home / "archive.tar.gz"
        other.write_bytes(self.archive.read_bytes())
        with self.assertRaisesRegex(ValueError, "wrong pinned archive filename"):
            self.resolve(archive=other)
        self.archive.write_bytes(b"incorrect")
        with self.assertRaisesRegex(ValueError, "archive digest"):
            self.resolve()

    def test_rewritten_manifest_and_ledger_cannot_authenticate_modified_compiler(self):
        path = self.target / "blood"
        path.write_bytes(b"malicious")
        manifest = json.loads(self.manifest)
        entry = next(item for item in manifest["files"] if item["path"] == "blood")
        entry.update(size=path.stat().st_size, sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        raw = m.encoded(manifest)
        self.write_private(self.target / "toolchain.json", raw)
        self.write_private(self.ledger, m.encoded({f"blood/{self.version}/{self.sha}": hashlib.sha256(raw).hexdigest()}))
        with self.assertRaisesRegex(ValueError, "lacks exact verified archive admission"):
            self.resolve()

    def test_manifest_and_file_tampering(self):
        (self.target / "toolchain.json").write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "manifest differs"):
            self.resolve()
        self.write_private(self.target / "toolchain.json", self.manifest)
        (self.target / "share/skill/.version").write_bytes(b"0.0.29\n")
        with self.assertRaisesRegex(ValueError, "file bytes differ"):
            self.resolve()

    def test_unknown_entry_never_read(self):
        unknown = self.target / "unknown-private.txt"
        unknown.write_bytes(b"synthetic canary")
        original = m.private.regular
        def guard(parent, name, **kwargs):
            if name == unknown.name:
                raise AssertionError("unknown file opened")
            return original(parent, name, **kwargs)
        with patch.object(m.private, "regular", side_effect=guard):
            with self.assertRaisesRegex(ValueError, "unknown entry"):
                self.resolve()

    def test_missing_legacy_symlink_and_bad_skill_mode_hold(self):
        (self.target / "std-store/sysroot.k2").unlink()
        with self.assertRaisesRegex(ValueError, "missing managed compiler file"):
            self.resolve()
        path = self.target / "std-store/sysroot.k2"
        path.symlink_to(self.archive)
        with self.assertRaises((ValueError, OSError)):
            self.resolve()
        path.unlink()
        path.write_bytes(self.files["std-store/sysroot.k2"])
        path.chmod(0o644)
        skill = self.target / "share/skill/SKILL.md"
        skill.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "file metadata mismatch"):
            self.resolve()

    def test_root_and_lock_replacement_hold(self):
        lock = self.root / ".generation.lock"
        lock.rename(self.root / ".old-lock")
        lock.touch(mode=0o600)
        with self.assertRaisesRegex(ValueError, "unadmitted managed authority"):
            self.resolve()

    def test_root_replaced_during_verification(self):
        original = m.verify_tree
        moved = self.root.with_name("displaced")
        def race(*args, **kwargs):
            original(*args, **kwargs)
            self.root.rename(moved)
            self.root.mkdir(mode=0o700)
        with patch.object(m, "verify_tree", side_effect=race):
            with self.assertRaisesRegex(ValueError, "authority path replaced"):
                self.resolve()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_compiler_directory_replacement_holds(self):
        original = m.verify_tree
        old = self.target.with_name("displaced")
        def race(*args, **kwargs):
            original(*args, **kwargs)
            self.target.rename(old)
            self.target.mkdir()
        with patch.object(m, "verify_tree", side_effect=race):
            with self.assertRaisesRegex(ValueError, "compiler directory replaced"):
                self.resolve()
        self.assertEqual(list(self.target.iterdir()), [])

    def test_legacy_or_symlink_root_refused_without_adoption(self):
        legacy = self.home / "legacy"
        self.root.rename(legacy)
        self.root.symlink_to(legacy, target_is_directory=True)
        with self.assertRaises((ValueError, OSError)):
            self.resolve()
        self.assertTrue(self.root.is_symlink())
        self.root.unlink()
        with self.assertRaises((ValueError, OSError)):
            self.resolve()
        self.assertFalse(self.root.exists())

    def test_known_nested_mount_held_before_opening_authority(self):
        original = m.storage.mount_table
        def nested():
            return [*original(), (self.target / "share", 99999, "fuse.fake")]
        regular = m.private.regular
        def guard(parent, name, **kwargs):
            if name == ".generation.lock":
                raise AssertionError("known nested mount not held")
            return regular(parent, name, **kwargs)
        with patch.object(m.storage, "mount_table", side_effect=nested), \
                patch.object(m.private, "regular", side_effect=guard):
            with self.assertRaisesRegex(ValueError, "nested managed mount held"):
                self.resolve()

    def test_held_exclusive_writer_refuses_shared_resolution(self):
        with m.private.directory(str(self.root)) as parent, m.private.regular(parent, ".generation.lock") as fd:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                self.resolve()

    def test_lost_ledger_and_interrupted_compile_stage_hold(self):
        self.ledger.unlink()
        with self.assertRaises(FileNotFoundError):
            self.resolve()
        self.write_private(self.ledger, m.encoded({f"blood/{self.version}/{self.sha}":self.manifest_sha}))
        (self.target.parent / ".blood-stage.partial").mkdir()
        with self.assertRaisesRegex(ValueError, "interrupted"):
            self.resolve()

    def test_unsupported_platform_before_path_io(self):
        with patch.object(m.sys, "platform", "darwin"), patch.object(m.storage, "canonical", side_effect=AssertionError("path touched")):
            with self.assertRaisesRegex(ValueError, "unsupported platform"):
                self.resolve()

    def provider_entrypoint_fixture(self, name, existing_build):
        # CI builds the real provider before running unittest. Copy only the
        # exact executable entrypoints and their dependencies into a private
        # fixture; never inspect, remove or assume absence of CI's .build.
        repo = self.home / name
        for relative in ("bin/with-blood", "bin/blood-toolchain", "lib/managed_blood.py",
                         "lib/safe_git.py", "lib/private_files.py", "core/SHA256SUMS"):
            target = repo / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / relative, target)
        if existing_build:
            artifact = repo / ".build" / "retained" / "fixture-output"
            artifact.parent.mkdir(parents=True)
            artifact.write_bytes(b"preexisting synthetic build output")
        return repo

    def provider_snapshot(self, repo):
        # Read only this disposable, known synthetic tree, not actual builds.
        # Directories' mtime and inode reveal transient creates/removals too;
        # omit atime since normal reads can legitimately change it.
        result = {}
        for path in [repo, *repo.rglob("*")]:
            st = path.lstat()
            relative = str(path.relative_to(repo))
            result[relative] = (st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns,
                                hashlib.sha256(path.read_bytes()).hexdigest()
                                if path.is_file() and not path.is_symlink() else None)
        return result

    def test_cli_managed_mode_never_falls_back_or_executes(self):
        fake = self.home / "fake"
        fake.mkdir()
        marker = self.home / "executed"
        for name in ("blood", "curl", "python3"):
            script = fake / name
            script.write_text(f"#!/bin/sh\nprintf x > '{marker}'\n")
            script.chmod(0o700)
        env = dict(os.environ, HOME=str(self.home), PATH=f"{fake}:/usr/bin:/bin")
        args = ["--version", self.version, "--archive", str(self.archive)]
        for existing_build in (False, True):
            with self.subTest(existing_build=existing_build):
                repo = self.provider_entrypoint_fixture(f"managed-cli-{existing_build}", existing_build)
                before = self.provider_snapshot(repo)
                for command in ([str(repo / "bin/with-blood"), "--managed", *args],
                                [str(repo / "bin/with-blood"), "--managed", *args, "blood"],
                                [str(repo / "bin/blood-toolchain"), "--resolve-managed", *args]):
                    result = subprocess.run(command, env=env, capture_output=True, timeout=15)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(result.stdout, b"")
                    self.assertFalse(marker.exists())
                    self.assertEqual(self.provider_snapshot(repo), before)

    def provider_version(self, repo):
        # Follow the released Linux platform pin, not a stale hard-coded
        # fixture version. A refresh updates this file and wrapper together.
        pins = (repo / "core/SHA256SUMS").read_text()
        values = re.findall(r"^[0-9a-f]{64}  blood-([0-9]+\.[0-9]+\.[0-9]+)-linux-x86_64\.tar\.gz$",
                            pins, re.MULTILINE)
        self.assertEqual(len(values), 1)
        return values[0]

    def test_legacy_wrapper_still_reuses_matching_path_compiler(self):
        fake = self.home / "legacy-bin"
        fake.mkdir()
        blood = fake / "blood"
        curl_marker = self.home / "legacy-curl-invoked"
        curl = fake / "curl"
        curl.write_text(f"#!/bin/sh\nprintf x > '{curl_marker}'\nexit 99\n")
        curl.chmod(0o700)
        env = dict(os.environ, HOME=str(self.home), PATH=f"{fake}:/usr/bin:/bin")
        for existing_build in (False, True):
            for next_pin in (False, True):
                with self.subTest(existing_build=existing_build, next_pin=next_pin):
                    repo = self.provider_entrypoint_fixture(
                        f"legacy-cli-{existing_build}-{next_pin}", existing_build)
                    if next_pin:
                        current = self.provider_version(repo)
                        major, minor, patch = map(int, current.split("."))
                        newer = f"{major}.{minor}.{patch + 1}"
                        # Model the actual pin refresh in this disposable copy.
                        # This is only a synthetic pin, never a real release fetch.
                        for relative in ("core/SHA256SUMS", "bin/with-blood"):
                            path = repo / relative
                            path.write_text(path.read_text().replace(current, newer))
                        self.assertEqual(self.provider_version(repo), newer)
                    version = self.provider_version(repo)
                    blood.write_text(f"#!/bin/sh\nprintf 'blood {version} synthetic\n'\n")
                    blood.chmod(0o700)
                    before = self.provider_snapshot(repo)
                    result = subprocess.run([str(repo / "bin/with-blood"), "/bin/sh", "-c",
                                             'printf "%s" "$BLOOD_TOOLCHAIN"'],
                                            env=env, capture_output=True, timeout=15)
                    self.assertFalse(curl_marker.exists(), "legacy matching pin took downloader path")
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout, b"local")
                    self.assertEqual(self.provider_snapshot(repo), before)



if __name__ == "__main__":
    unittest.main()
