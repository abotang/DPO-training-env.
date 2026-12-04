"""The review API joins one candidate with its saved blue-visible snapshot."""

import http.client
import json
import tempfile
import threading
import unittest
from unittest.mock import patch

from dpo_workbench.server import create_server


class VisualHTTPTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.server = create_server(self.folder.name, 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        self.folder.cleanup()

    def request(self, path, body=None):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        headers = {"X-DPO-Token": self.server.csrf_token,
                   "Content-Type": "application/json"}
        connection.request("POST" if body is not None else "GET", path,
                           json.dumps(body, ensure_ascii=False).encode() if body is not None else None,
                           headers)
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, json.loads(data) if response.getheader("Content-Type", "").startswith("application/json") else data

    def test_joint_core_preview_and_exact_demo_input_route(self):
        frame = {"ScenarioName": "game", "CurrentTime": "2026-01-01T00:00:00Z",
                 "ScenarioSimStartOrStop": 0, "side": [
                     {"id": "blue", "name": "蓝方", "color": "#0000ff",
                      "activeUnits": [{"id": "b1", "name": "blue", "UnitType": "Ship",
                                       "Latitude": 20, "Longitude": 120}],
                      "contacts": [{"id": "t1", "name": "seen", "SideColor": "#ff0000",
                                    "Latitude": 21, "Longitude": 121}]},
                     {"id": "red", "name": "红方", "color": "#ff0000",
                      "activeUnits": [{"id": "hidden", "name": "UNOBSERVED_RED_SECRET"}],
                      "contacts": []},
                 ]}
        status, data = self.request("/api/snapshots", {"situation": frame,
            "scenario_time": "2026-01-01T00:00:00Z", "start_time": "2026-01-01T00:00:00Z"})
        self.assertEqual(status, 201)
        snapshot_id = data["snapshot"]["id"]
        self.assertNotIn("UNOBSERVED_RED_SECRET", json.dumps(data, ensure_ascii=False))
        fake = {"role": "joint", "system_prompt": "joint system",
                "prompt": [{"role": "system", "content": "joint system"},
                           {"role": "user", "content": '{"situation":{"units":{},"contacts":{}}}'}]}
        with patch("dpo_workbench.server.build_demo_joint_input", return_value=fake) as build:
            status, case = self.request(f"/api/snapshots/{snapshot_id}/demo-joint-case",
                                        {"template_id": "phase_initial", "instruction": "opening"})
        self.assertEqual(status, 201)
        build.assert_called_once()
        self.assertEqual(case["case"]["prompt"], fake["prompt"][1]["content"])
        self.assertIn("角色:joint", case["case"]["tags"])
        candidate = self.server.store.add_candidate(case["case"]["id"], {
            "content": '{"version":1,"core_airspace":{"center":{"lat":20.5,"lon":120.5},"radius_km":30}}',
        })["candidates"][0]
        status, preview = self.request(f"/api/cases/{case['case']['id']}/preview/{candidate['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(preview["shapes"][0]["id"], "core_airspace")
        self.assertEqual({item["id"] for item in preview["markers"]}, {"b1", "t1"})
        self.assertNotIn("UNOBSERVED_RED_SECRET", json.dumps(preview, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
