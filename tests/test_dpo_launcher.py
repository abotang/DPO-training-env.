import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from dpo_workbench.server import main


class LauncherTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows batch entry point")
    def test_desktop_batch_entry_point_runs_without_cmd_line_split(self):
        root = Path(__file__).resolve().parent.parent
        result = subprocess.run(
            ["cmd", "/d", "/c", "call", str(root / "启动DPO数据平台.cmd"), "--help"],
            cwd=root, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("--no-browser", result.stdout)

    def test_reserved_windows_port_falls_back_to_os_assigned_loopback_port(self):
        with tempfile.TemporaryDirectory() as directory:
            for errno in (13, 10013, 10048):
                with self.subTest(errno=errno):
                    server = Mock()
                    server.server_address = ("127.0.0.1", 54321)
                    server.store = SimpleNamespace(data_dir=Path(directory))
                    server.serve_forever.side_effect = KeyboardInterrupt
                    with patch("dpo_workbench.server.create_server", side_effect=[PermissionError(errno, "reserved port"), server]) as create:
                        with patch("builtins.print"):
                            self.assertEqual(main(["--data-dir", directory, "--port", "8877", "--no-browser"]), 0)
                    self.assertEqual(create.call_args_list[1].args, (Path(directory), 0))
                    server.server_close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
