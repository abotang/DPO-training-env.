"""Opening joint prompt capture never sends model calls or task mutations."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import patch

from dpo_workbench.demo_bridge import DemoBridgeError, build_demo_joint_input


BLUE = "11111111-1111-4111-8111-111111111111"
FACILITY = "22222222-2222-4222-8222-222222222222"
CONTACT = "33333333-3333-4333-8333-333333333333"
OPENING = "2026-12-04 09:00:00"
DEMO_ROOT = Path.home() / "Desktop" / "wyp模型演示"


def opening_snapshot():
    return {
        "scenario_time": OPENING, "start_time": OPENING,
        "time_before": OPENING, "time_after": OPENING,
        "situation": {
            "ScenarioName": "WYP", "ScenarioGuid": "game-demo",
            "CurrentTime": OPENING, "ScenarioSimStartOrStop": 0,
            "side": [
                {"id": "red", "name": "乱码", "color": "#ff0000",
                 "activeUnits": [{"id": "hidden-red", "UnitType": "Aircraft"}]},
                {"id": BLUE, "name": "����", "color": "#0000ff",
                 "activeUnits": [{"id": FACILITY, "name": "己方设施", "UnitType": "Facility",
                                  "Latitude": 20.1, "Longitude": 115.2}],
                 "contacts": [{"id": CONTACT, "name": "已探测敌机", "UnitType": "Aircraft",
                               "Latitude": 21.5, "Longitude": 116.1, "SideColor": "#ff0000"},
                              {"id": "not-red", "SideColor": "#ffffff"}]},
            ],
        },
    }


class DemoBridgeValidationTests(unittest.TestCase):
    def test_noninitial_and_no_blue_rejected_before_child_process(self):
        cases = []
        running = opening_snapshot()
        running["situation"]["ScenarioSimStartOrStop"] = 1
        cases.append(running)
        later = opening_snapshot()
        later["scenario_time"] = "2026-12-04 09:01:00"
        cases.append(later)
        missing = opening_snapshot()
        missing["situation"]["side"] = missing["situation"]["side"][:1]
        cases.append(missing)
        with patch("dpo_workbench.demo_bridge.subprocess.run") as run:
            for snapshot in cases:
                with self.subTest(snapshot=snapshot), self.assertRaises(DemoBridgeError):
                    build_demo_joint_input(snapshot, DEMO_ROOT, "执行任务")
            run.assert_not_called()

    def test_remote_rest_address_is_rejected_before_child_process(self):
        with patch("dpo_workbench.demo_bridge.subprocess.run") as run:
            with self.assertRaisesRegex(DemoBridgeError, "本机"):
                build_demo_joint_input(opening_snapshot(), DEMO_ROOT, "执行任务",
                                       api_base="https://example.com/ApiCtrl/api")
            run.assert_not_called()


@unittest.skipUnless(DEMO_ROOT.is_dir(), "桌面演示项目不可用")
class DemoBridgeIntegrationTests(unittest.TestCase):
    def test_real_demo_joint_messages_only_use_blue_visible_snapshot(self):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                requests.append(("GET", self.path))
                if self.path.startswith("/ApiCtrl/api/GetScenarioTime"):
                    data = {"code": 0, "data": {"CurrentTime": OPENING,
                            "StartTime": OPENING, "EndTime": "2026-12-04 10:00:00"}}
                elif self.path.startswith("/ApiCtrl/api/ScenArea"):
                    data = {"code": 0, "data": {"sideAreas": [
                        {"guid": BLUE, "areaTypes": []}]}}
                elif self.path.startswith("/ApiCtrl/api/MissionGant"):
                    data = {"code": 0, "data": None}
                else:
                    self.send_error(404)
                    return
                body = json.dumps(data).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                requests.append(("POST", self.path))
                self.send_error(405)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        result = build_demo_joint_input(
            opening_snapshot(), DEMO_ROOT, "请依据当前态势安排任务",
            api_base=f"http://127.0.0.1:{server.server_port}/ApiCtrl/api", timeout=30)
        self.assertEqual(result["role"], "joint")
        self.assertEqual(result["prompt"][0], {"role": "system", "content": result["system_prompt"]})
        self.assertIn("prompts/phases/reconnaissance/joint.md", result["system_prompt"])
        context = json.loads(result["prompt"][1]["content"])
        self.assertEqual(context["instruction"], "请依据当前态势安排任务")
        self.assertEqual(context["situation"]["side"]["name"], "蓝方")
        self.assertEqual(context["situation"]["units"]["army"][0]["guid"], FACILITY)
        self.assertEqual([row["guid"] for row in context["situation"]["contacts"]["air"]], [CONTACT])
        self.assertEqual(context["situation"]["operational_rules"]["campaign_phase"]["phase"], "reconnaissance")
        self.assertEqual(context["situation"]["operational_rules"]["navy_land_target_name"], "")
        self.assertNotIn("known_enemy_airfields", context["situation"])
        self.assertNotIn("prior_target_review", context)
        self.assertNotIn("hidden-red", result["prompt"][1]["content"])
        self.assertTrue(requests)
        self.assertTrue(all(method == "GET" for method, _ in requests))
        self.assertFalse(any("chat/completions" in path or "Create" in path for _, path in requests))


if __name__ == "__main__":
    unittest.main()
