"""The optional Mozi overlay install must be small and repeatable."""

from pathlib import Path
import tempfile
import unittest

from install_mozi_overlay import install, PREVIEW_SCRIPT, SDK_SCRIPT


class MoziOverlayInstallerTests(unittest.TestCase):
    def test_installs_once_and_refreshes_script_without_duplicate_tag(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            html = root / "2D"
            (html / "femap").mkdir(parents=True)
            index = html / "index.html"
            index.write_text("<body>" + SDK_SCRIPT + "</body>", encoding="utf-8")
            source = root / "mozi_overlay.js"
            source.write_text("// preview v1", encoding="utf-8")
            first = install(html, source)
            self.assertTrue(first["changed_index"])
            self.assertTrue(first["backup"].exists())
            self.assertEqual(first["backup"].read_text(encoding="utf-8"),
                             "<body>" + SDK_SCRIPT + "</body>")
            self.assertEqual(index.read_text(encoding="utf-8").count(PREVIEW_SCRIPT), 1)
            source.write_text("// preview v2", encoding="utf-8")
            second = install(html, source)
            self.assertFalse(second["changed_index"])
            self.assertIsNone(second["backup"])
            self.assertEqual((html / "femap" / "dpo-preview.js").read_text(encoding="utf-8"),
                             "// preview v2")
            self.assertEqual(index.read_text(encoding="utf-8").count(PREVIEW_SCRIPT), 1)


if __name__ == "__main__":
    unittest.main()
