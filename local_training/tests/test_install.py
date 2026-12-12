"""Installer smoke tests using a tiny disposable upstream repository."""
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location("board_install", Path(__file__).resolve().parents[1] / "install.py")
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)


class InstallTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "训练 目录"
        self.package = self.root.parent / "源码"
        self.repo = self.root / "LlamaFactory"
        self.library = self.repo / "src/llamafactory"
        self.existing = self.library / "webui/interface.py"
        self.existing.parent.mkdir(parents=True)
        (self.library / "extras").mkdir()
        (self.package / "overlay").mkdir(parents=True)
        (self.package / "extras").mkdir()
        for rel in ("启动训练界面.cmd", "open_board.py", "extras/board_metrics.py",
                    "overlay/view.py", "overlay/view.html", "overlay/view.css", "overlay/ignored.txt"):
            (self.package / rel).write_bytes(b"example\n")
        self.existing.write_bytes(b"old\n")
        self.git("init", "-q")
        self.git("config", "core.autocrlf", "false")
        self.git("add", "src")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "commit", "-q", "--no-gpg-sign", "-m", "test upstream")
        self.existing.write_bytes(b"new\n")
        self.diff = self.package / "upstream.patch"
        self.diff.write_bytes(self.git("diff"))
        self.existing.write_bytes(b"old\n")
        options = patch.multiple(installer, PACKAGE=self.package, UPSTREAM=self.git("rev-parse", "HEAD").decode().strip())
        options.start()
        self.addCleanup(options.stop)

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True).stdout

    def snapshot(self):
        return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.root.rglob("*") if p.is_file()}

    def test_check_is_read_only_including_git_index(self):
        before = self.snapshot()
        self.assertEqual(installer.main([str(self.root), "--check"]), 0)
        self.assertEqual(self.snapshot(), before)

    def test_install_and_preserve_identical_existing_launcher(self):
        launcher = self.root / "open_board.py"
        launcher.write_bytes(b"example\n")
        modified = launcher.stat().st_mtime_ns
        self.assertEqual(installer.install(self.root), 5)
        self.assertEqual(self.existing.read_bytes(), b"new\n")
        self.assertEqual(launcher.stat().st_mtime_ns, modified)
        self.assertTrue((self.root / "启动训练界面.cmd").is_file())
        for rel in ("extras/board_metrics.py", "webui/view.py", "webui/view.html", "webui/view.css"):
            self.assertEqual((self.library / rel).read_bytes(), b"example\n")
        self.assertFalse((self.library / "webui/ignored.txt").exists())

    def test_bad_revision(self):
        with patch.object(installer, "UPSTREAM", "0" * 40), self.assertRaisesRegex(ValueError, "版本不匹配"):
            installer.install(self.root)

    def test_dirty_or_untracked_checkout(self):
        (self.repo / "notes").write_text("mine")
        with self.assertRaisesRegex(ValueError, "工作区"):
            installer.install(self.root)
        (self.repo / "notes").unlink()
        self.existing.write_bytes(b"local edits\n")
        with self.assertRaisesRegex(ValueError, "工作区"):
            installer.install(self.root)
        self.assertEqual(self.existing.read_bytes(), b"local edits\n")

    def test_conflicting_launcher_does_not_modify_checkout(self):
        (self.root / "启动训练界面.cmd").write_bytes(b"local changes")
        before = self.snapshot()
        for check in (True, False):
            with self.assertRaisesRegex(ValueError, "保留现有文件"):
                installer.install(self.root, check=check)
        self.assertEqual(before, self.snapshot())

    def test_incompatible_patch_fails_before_copying(self):
        self.diff.write_bytes(self.diff.read_bytes().replace(b"-old", b"-obsolete"))
        before = self.snapshot()
        with self.assertRaises(ValueError):
            installer.install(self.root)
        self.assertEqual(before, self.snapshot())

    def test_cleanup_new_sources_if_git_apply_fails(self):
        original = installer.git

        def fail_apply(repo, *args):
            if args == ("apply", str(self.diff)):
                raise ValueError("simulated failure")
            return original(repo, *args)

        before = self.snapshot()
        with patch.object(installer, "git", fail_apply), self.assertRaisesRegex(ValueError, "simulated"):
            installer.install(self.root)
        self.assertEqual(before, self.snapshot())


if __name__ == "__main__":
    unittest.main()
