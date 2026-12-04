"""Legacy Mozi snapshots must be redacted before they are served again."""

import json
from pathlib import Path
import tempfile
import unittest

from dpo_workbench.scenario_store import ScenarioStore


class VisibilityMigrationTests(unittest.TestCase):
    def test_reopen_scrubs_legacy_red_inventory(self):
        with tempfile.TemporaryDirectory() as folder:
            store = ScenarioStore(folder)
            frame = {
                "ScenarioName": "game", "CurrentTime": "2026-01-01T00:00:00Z",
                "ScenarioSimStartOrStop": 0,
                "side": [
                    {"id": "blue", "name": "蓝方", "color": "#0000ff",
                     "activeUnits": [{"id": "b1", "name": "blue ship", "UnitType": "Ship"}],
                     "contacts": [{"id": "track1", "name": "visible target", "SideColor": "#ff0000"}]},
                    {"id": "red", "name": "红方", "color": "#ff0000",
                     "activeUnits": [{"id": "secret", "name": "UNOBSERVED_RED_SECRET", "UnitType": "Aircraft"}],
                     "contacts": []},
                ],
            }
            saved = store.add_snapshot({"situation": frame})["snapshot"]
            self.assertEqual(len(saved["situation"]["side"]), 1)
            # Emulate the earlier on-disk format without invoking the old app.
            with store.connect() as db:
                db.execute("UPDATE snapshots SET situation=?,digest=? WHERE id=?",
                           (json.dumps(frame), "legacy-digest", saved["id"]))
            reopened = ScenarioStore(folder)
            visible = reopened.get_snapshot(saved["id"])["snapshot"]["situation"]
            self.assertEqual([row["id"] for row in visible["side"]], ["blue"])
            self.assertEqual([row["id"] for row in visible["side"][0]["contacts"]], ["track1"])
            self.assertNotIn(b"UNOBSERVED_RED_SECRET", Path(folder, "workbench.sqlite3").read_bytes())


if __name__ == "__main__":
    unittest.main()
