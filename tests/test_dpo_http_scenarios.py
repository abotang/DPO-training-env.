"""Exercise the snapshot -> phase -> immutable sample workflow over HTTP."""
import http.client
import json
import tempfile
import threading
import unittest
from unittest.mock import patch

from dpo_workbench.server import create_server


class ScenarioHTTPTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.server = create_server(self.directory.name, port=0)
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        self.token = self.server.csrf_token

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.worker.join(2)
        self.directory.cleanup()

    def request(self, path, body=None):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=10)
        headers = {"X-DPO-Token": self.token, "Content-Type": "application/json"}
        connection.request("POST" if body is not None else "GET", path,
                           body=json.dumps(body, ensure_ascii=False).encode() if body is not None else None,
                           headers=headers)
        response = connection.getresponse()
        status, data = response.status, json.loads(response.read().decode())
        connection.close()
        return status, data

    def test_snapshot_phase_creation_and_template_changes_preserve_history(self):
        status, bootstrap = self.request("/api/bootstrap")
        self.assertEqual(status, 200)
        self.assertEqual(len(bootstrap["templates"]), 4)
        self.assertEqual(bootstrap["snapshots"], [])
        status, result = self.request("/api/snapshots", {
            "situation": {"ScenarioName": "NPC shop", "CurrentTime": "2026-12-04 09:05:00", "player": {"inventory": {"potions": 0}}},
            "start_time": "2026-12-04 09:00:00",
        })
        self.assertEqual(status, 201)
        snapshot = result["snapshot"]
        self.assertEqual(snapshot["elapsed_seconds"], 300)
        self.assertEqual(snapshot["source"], "manual")
        status, detail = self.request("/api/cases", {"snapshot_id": snapshot["id"], "template_id": "phase_initial", "instruction": "Explain current shop inventory."})
        self.assertEqual(status, 201)
        self.assertEqual(detail["context"]["template_version"], 1)
        self.assertIn("2026-12-04 09:05:00", detail["case"]["prompt"])
        original_prompt = detail["case"]["prompt"]
        self.request("/api/templates", {"id": "phase_initial", "name": "New phase name", "instruction": "New instructions"})
        status, loaded = self.request("/api/cases/" + detail["case"]["id"])
        self.assertEqual(status, 200)
        self.assertEqual(loaded["case"]["prompt"], original_prompt)
        self.assertEqual(loaded["context"]["phase_name"], "初始阶段")
        self.assertEqual(loaded["context"]["template_version"], 1)
        status, snapshot_loaded = self.request("/api/snapshots/" + snapshot["id"])
        self.assertEqual(snapshot_loaded["snapshot"]["situation"]["player"]["inventory"], {"potions": 0})

    def test_capture_is_explicit_and_stores_observation_bounds(self):
        captured = {"situation": {"ScenarioName": "Game demo", "side": [
                    {"id": "blue", "name": "蓝方", "color": "#0000ff", "activeUnits": [], "contacts": []}]}, "scenario_name": "Game demo",
                    "scenario_time": "2026-12-04 09:05:02", "start_time": "2026-12-04 09:00:00",
                    "source": "middleware", "time_source": "rest.after.CurrentTime",
                    "time_before": "2026-12-04 09:05:00", "time_after": "2026-12-04 09:05:02"}
        with patch("dpo_workbench.server.capture_situation", return_value=captured) as capture:
            self.request("/api/bootstrap")
            capture.assert_not_called()
            status, result = self.request("/api/middleware/capture", {"initial_only": False})
            self.assertEqual(status, 201)
            capture.assert_called_once()
        self.assertEqual(result["snapshot"]["source"], "middleware")
        self.assertEqual(result["snapshot"]["time_before"], captured["time_before"])
        self.assertEqual(result["snapshot"]["time_after"], captured["time_after"])

    def test_live_preview_reads_current_stage_without_saving_or_exposing_red_tree(self):
        current = {"situation": {"ScenarioName": "新想定", "ScenarioSimStartOrStop": 1,
                   "side": [
                       {"id": "blue", "name": "蓝方", "color": "#0000ff",
                        "activeUnits": [{"id": "own-1"}],
                        "contacts": [{"id": "seen-1", "SideColor": "#ff0000"}]},
                       {"id": "red", "name": "红方", "color": "#ff0000",
                        "activeUnits": [{"id": "hidden-red"}], "contacts": []},
                   ]}, "scenario_name": "新想定", "scenario_time": "2026-12-07 09:05:00",
                   "start_time": "2026-12-07 09:00:00", "time_before": "2026-12-07 09:05:00",
                   "time_after": "2026-12-07 09:05:00", "source": "middleware"}
        with patch("dpo_workbench.server.capture_situation", return_value=current) as capture:
            status, preview = self.request("/api/middleware/live")
        self.assertEqual(status, 200)
        capture.assert_called_once()
        self.assertFalse(preview["initial_ready"])
        self.assertEqual(preview["live"]["scenario_time"], "2026-12-07 09:05:00")
        self.assertEqual(len(preview["live"]["situation"]["side"]), 1)
        self.assertEqual(preview["live"]["situation"]["side"][0]["contacts"][0]["id"], "seen-1")
        self.assertNotIn("hidden-red", json.dumps(preview))
        self.assertEqual(self.server.store.list_snapshots(), [])
        self.assertEqual(self.server.store.stats()["cases"], 0)

    def test_initial_only_is_default_and_failed_gate_saves_nothing(self):
        with patch("dpo_workbench.server.capture_initial_situation", side_effect=ValueError("已开始推演，请重新加载想定")) as initial:
            with patch("dpo_workbench.server.capture_situation") as ordinary:
                status, result = self.request("/api/middleware/capture", {})
                self.assertEqual(status, 400)
                self.assertIn("已开始推演", result["error"])
                initial.assert_called_once()
                ordinary.assert_not_called()
        self.assertEqual(self.server.store.list_snapshots(), [])
        self.assertEqual(self.server.store.stats()["cases"], 0)

    def test_missing_scenario_time_does_not_fall_back_to_wall_clock(self):
        status, response = self.request("/api/snapshots", {"situation": {"player": {"inventory": {}}}})
        self.assertEqual(status, 400)
        self.assertIn("想定时间", response["error"])
        self.assertEqual(self.request("/api/snapshots")[1]["snapshots"], [])


if __name__ == "__main__":
    unittest.main()
