import os
from pathlib import Path
import tempfile
import unittest

from core import paths, services


class WorkspaceShell(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.workspace = self.root / "workspace"
        self.addCleanup(setattr, paths, "WORKSPACE", paths.WORKSPACE)
        paths.WORKSPACE = str(self.workspace)
        self.addCleanup(setattr, paths, "SANDBOX_CONF", paths.SANDBOX_CONF)
        paths.SANDBOX_CONF = str(self.root / "sandbox.conf")

    def test_workspace_symlink_cannot_redirect_creation(self):
        outside = self.root / "outside"
        outside.mkdir()
        self.workspace.symlink_to(outside)
        services.write_workspace_shell()
        self.assertEqual(list(outside.iterdir()), [])

    def test_linked_startup_files_are_left_alone(self):
        self.workspace.mkdir()
        outside = self.root / "outside"
        outside.touch()
        other = self.root / "other"
        other.touch()
        (self.workspace / ".bashrc").symlink_to(outside)
        (self.workspace / ".profile").hardlink_to(other)
        missing = self.root / "missing"
        (self.workspace / ".zshrc").symlink_to(missing)
        services.write_workspace_shell()
        self.assertEqual(outside.read_bytes(), b"")
        self.assertEqual(other.read_bytes(), b"")
        self.assertFalse(missing.exists())
        self.assertTrue((self.workspace / ".bashrc").is_symlink())
        self.assertTrue((self.workspace / ".profile").samefile(other))
        self.assertTrue((self.workspace / ".zshrc").is_symlink())

    def test_unsafe_entries_do_not_interrupt_startup(self):
        self.workspace.mkdir()
        (self.workspace / ".zshrc").mkdir()
        fifo = self.workspace / ".bashrc"
        os.mkfifo(fifo)
        (self.workspace / ".profile").write_bytes(b"\xff")
        services.write_workspace_shell()
        self.assertTrue(fifo.is_fifo())
        self.assertTrue((self.workspace / ".zshrc").is_dir())
        self.assertEqual((self.workspace / ".profile").read_bytes(), b"\xff")

    def test_refresh_never_writes_to_an_existing_inode(self):
        services.write_workspace_shell()
        user = self.workspace / ".profile"
        user.write_text("export CUSTOM=1\n")
        managed = self.workspace / ".bashrc"
        stale = "# LocalLLM offline software: stale\n"
        managed.write_text(stale)
        with managed.open() as original:
            services.write_workspace_shell()
            self.assertEqual(original.read(), stale)
        self.assertEqual(managed.read_text(), (self.workspace / ".zshrc").read_text())
        self.assertIn("offline-env.sh", managed.read_text())
        self.assertEqual(user.read_text(), "export CUSTOM=1\n")
