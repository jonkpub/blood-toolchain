"""Test utility reuse without a compiler, a Git remote or the user's files."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ToolCache(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="cached tools ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ("bin/build-blood-tools", "lib/tool_cache.py", "core/SHA256SUMS",
                     "environments/verify-blood-cli.sh"):
            dest = self.root / name
            dest.parent.mkdir(exist_ok=True)
            shutil.copy2(ROOT / name, dest)
        self.env = dict(os.environ, HOME=str(self.root), PATH=str(self.root / "bin") + ":/usr/bin:/bin")
        self.env.pop("BLOOD_SOURCE", None)
        self.env.pop("BLOOD_STD_STORE", None)
        self.env["BLOOD_CC"] = str(self.root / "bin/clang")
        for name in ("blood", "clang"):
            prog = self.root / "bin" / name
            prog.write_text("#!/bin/sh\necho fixture\n")
            prog.chmod(0o755)
        self.bin = self.root / ".build/blood-bin"
        self.bin.mkdir(parents=True)
        self.stage = self.root / ".build/stage"
        self.stage.mkdir()
        for n in ["one", "two", ".blood-version"]:
            (self.stage / n).write_text(n)
            (self.stage / n).chmod(0o755)
        self.key = self.run_cache("key", "host").strip()
        self.run_cache("save", self.key, str(self.stage), "one", "two")
        for n in ["one", "two", ".blood-version"]:
            (self.stage / n).rename(self.bin / n)
        self.receipt = self.root / ".build/utilities.json"
        (self.stage / "receipt").rename(self.receipt)

    def run_cache(self, *args, ok=True):
        p = subprocess.run(["python3", "-I", "-B", "lib/tool_cache.py", *args],
                           cwd=self.root, env=self.env, text=True, capture_output=True)
        self.assertEqual(p.returncode == 0, ok, p.stderr)
        return p.stdout

    def stale(self, ok=True):
        return self.run_cache("stale", self.key, "one", "two", ok=ok).splitlines()

    def test_per_tool_integrity(self):
        self.assertEqual(self.stale(), [])
        (self.bin / "one").write_text("changed")
        self.assertEqual(self.stale(), ["one"])
        (self.bin / "two").chmod(0o777)
        self.assertEqual(self.stale(), ["one", "two"])
        (self.bin / "one").unlink()
        (self.bin / "one").symlink_to("two")
        self.stale(ok=False)

    def test_override_and_receipt_safety(self):
        self.env["BLOOD_STD_STORE"] = str(self.stage / "custom")
        self.assertNotEqual(self.run_cache("key", "host").strip(), self.key)
        del self.env["BLOOD_STD_STORE"]
        self.assertEqual(self.run_cache("key", "host").strip(), self.key)
        self.receipt.chmod(0o666)
        self.assertEqual(self.stale(), ["one", "two"])
        self.receipt.chmod(0o600)
        self.assertEqual(self.stale(), [])
        os.link(self.bin / "one", self.stage / "foreign")
        self.stale(ok=False)

    def test_compiler_and_marker(self):
        with (self.root / "bin/clang").open("a") as compiler:
            compiler.write("# different compiler, same version\n")
        self.assertNotEqual(self.run_cache("key", "host").strip(), self.key)
        marker = self.bin / ".blood-version"
        marker.write_text("different pin")
        self.assertEqual(self.stale(), ["one", "two"])
        marker.unlink()
        marker.symlink_to(self.bin / "one")
        self.stale(ok=False)

    def test_inputs(self):
        (self.root / "core/main.blood").write_text("// reporter change")
        self.assertEqual(self.run_cache("key", "host").strip(), self.key)
        self.env["BLOOD_CPU"] = "test-generation"
        self.assertNotEqual(self.run_cache("key", "host").strip(), self.key)
        self.receipt.write_text("bad receipt")
        self.assertEqual(self.stale(), ["one", "two"])
        self.receipt.unlink()
        self.receipt.symlink_to(self.bin / ".blood-version")
        self.stale(ok=False)
