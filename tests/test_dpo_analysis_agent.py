"""Situation analysis uses blue observations and remains an independent DPO case."""

import copy
import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dpo_workbench.analysis_agent import (ANALYSIS_INSTRUCTION, LEGACY_ANALYSIS_INSTRUCTION,
                                          LEGACY_ANALYSIS_SYSTEM, AnalysisError,
                                          build_analysis_prompt, validate_analysis_json)
from dpo_workbench.providers import GenerationManager
from dpo_workbench.scenario_store import ScenarioStore
from dpo_workbench.server import Handler
from dpo_workbench.store import Store


def raw_situation():
    return {"ScenarioName": "wyp", "ScenarioGuid": "game-1",
            "CurrentTime": "2021-05-05 09:00:00", "StartTime": "2021-05-05 09:00:00",
            "side": [
                {"id": "red", "name": "红方", "color": "#ff0000", "activeUnits": [
                    {"id": "secret-red", "name": "未探测隐蔽目标", "UnitType": "Aircraft",
                     "Latitude": 20, "Longitude": 118}], "contacts": []},
                {"id": "blue", "name": "乱码", "color": "#0000ff", "activeUnits": [
                    {"id": "blue-air", "name": "己方飞机", "UnitType": "Aircraft",
                     "Latitude": 18, "Longitude": 115}], "contacts": [
                    {"id": "seen-red", "name": "已探测目标", "SideColor": "#ff0000",
                     "UnitType": "Aircraft", "Latitude": 19, "Longitude": 117},
                    {"id": "friendly-echo", "name": "己方回波", "SideColor": "#0000ff",
                     "Latitude": 18, "Longitude": 115}]}],
            "FightTree": [{"SideID": "red", "FightTree": [{"id": "parked-red", "name": "敌方停场机"}]}]}


def good_answer():
    friendly = {"source": "friendly_unit", "guid": "{BLUE-AIR}", "fact": "己方飞机在西侧"}
    observed = {"source": "observed_contact", "guid": "seen-red", "fact": "东侧已有接触"}
    return {"overall_situation": {"assessment": "己方西侧，接触东侧", "evidence": [friendly, observed],
                                  "uncertainty": "仅覆盖当前探测范围"},
            "own_defense_focus": {"assessment": "己方防御重心在西侧", "center": {"lat": 18, "lon": 115},
                                  "radius_km": 35, "evidence": [friendly], "uncertainty": "半径为候选"},
            "enemy_attack_axis": {"assessment": "可能由东向西", "start": {"lat": 19, "lon": 117},
                                  "end": {"lat": 18, "lon": 115}, "evidence": [observed],
                                  "uncertainty": "未探测目标无法判断"},
            "core_airspace": {"center": {"lat": 18.5, "lon": 116}, "radius_km": 55,
                              "basis": "己方与接触相对位置", "evidence": [friendly, observed],
                              "uncertainty": "候选区域需人工复核"}}


class AnalysisAgentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = ScenarioStore(self.temp.name)
        self.snapshot = self.store.add_snapshot({"situation": raw_situation()})["snapshot"]

    def case(self):
        return self.store.create_analysis_case(self.snapshot["id"], {})

    def legacy_json_case(self):
        prompt = build_analysis_prompt(self.snapshot, LEGACY_ANALYSIS_INSTRUCTION)
        old = Store.create_case(self.store, {"prompt": prompt,
            "system_prompt": LEGACY_ANALYSIS_SYSTEM, "tags": ["角色:situation_analysis"]})
        case_id = old["case"]["id"]
        with self.store.connect() as db:
            db.execute("INSERT INTO case_context VALUES (?,?,?,?,?,?,?)", (
                case_id, self.snapshot["id"], "situation_analysis_initial", 1,
                "态势分析 · 初始阶段", LEGACY_ANALYSIS_INSTRUCTION, "legacy-group"))
        return self.store.get_case(case_id)

    def test_case_freezes_exact_user_instruction_and_only_blue_visible_facts(self):
        detail = self.case()
        payload = json.loads(detail["case"]["prompt"])
        self.assertEqual(payload["instruction"], ANALYSIS_INSTRUCTION)
        self.assertEqual(payload["situation"]["visibility_scope"], "blue_observed_only")
        self.assertEqual({row["guid"] for row in payload["situation"]["friendly_units"]}, {"blue-air"})
        self.assertEqual({row["guid"] for row in payload["situation"]["observed_contacts"]}, {"seen-red"})
        self.assertNotIn("secret-red", detail["case"]["prompt"])
        self.assertNotIn("parked-red", detail["case"]["prompt"])
        self.assertNotIn("friendly-echo", detail["case"]["prompt"])
        self.assertIn("角色:situation_analysis", detail["case"]["tags"])
        self.assertEqual(detail["context"]["template_id"], "situation_analysis_initial")
        self.assertEqual(self.case()["case"]["id"], detail["case"]["id"])
        self.assertNotIn("demo_joint_initial", {row["id"] for row in self.store.list_templates()})

    def test_new_instruction_creates_new_case_and_deletion_keeps_snapshot(self):
        old = self.case()
        old_id = old["case"]["id"]
        changed = self.store.create_analysis_case(self.snapshot["id"], {
            "instruction": "分析当前态势，先说明已探测目标，再建议核心区域。",
        })
        self.assertNotEqual(changed["case"]["id"], old_id)
        self.assertEqual(json.loads(changed["case"]["prompt"])["instruction"],
                         "分析当前态势，先说明已探测目标，再建议核心区域。")
        self.assertEqual(self.store.create_analysis_case(self.snapshot["id"], {
            "instruction": "分析当前态势，先说明已探测目标，再建议核心区域。",
        })["case"]["id"], changed["case"]["id"])
        candidate_id = self.store.add_candidate(old_id, {"content": "旧方案"})["candidates"][0]["id"]
        with self.store.connect() as db:
            db.execute("INSERT INTO demo_trace_imports VALUES (?,?,?,?)", (
                "old-session", "old-call", old_id, candidate_id))
        deleted = self.store.delete_case(old_id)
        self.assertEqual(deleted["snapshot_id"], self.snapshot["id"])
        self.assertEqual(deleted["removed_candidates"], 1)
        self.assertEqual(self.store.get_snapshot(self.snapshot["id"])["snapshot"]["id"], self.snapshot["id"])
        self.assertEqual(self.store.get_case(changed["case"]["id"])["case"]["id"], changed["case"]["id"])
        self.assertNotIn(candidate_id, {row["id"] for row in self.store.get_case(changed["case"]["id"])["candidates"]})
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM demo_trace_imports WHERE case_id=?", (old_id,)).fetchone()[0], 0)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_validator_checks_observed_evidence_and_geometry(self):
        prompt = self.case()["case"]["prompt"]
        answer = good_answer()
        self.assertEqual(validate_analysis_json(json.dumps(answer, ensure_ascii=False), prompt), answer)
        unknown = copy.deepcopy(answer)
        unknown["enemy_attack_axis"]["evidence"][0]["guid"] = "secret-red"
        with self.assertRaisesRegex(AnalysisError, "引用无效"):
            validate_analysis_json(json.dumps(unknown, ensure_ascii=False), prompt)
        bad_location = copy.deepcopy(answer)
        bad_location["core_airspace"]["center"]["lat"] = 1000
        with self.assertRaisesRegex(AnalysisError, "坐标无效"):
            validate_analysis_json(json.dumps(bad_location, ensure_ascii=False), prompt)
        with self.assertRaises(AnalysisError):
            validate_analysis_json('{"number":1e400}', prompt)

    def test_missing_geometry_can_be_explicitly_uncertain(self):
        answer = good_answer()
        answer["own_defense_focus"]["center"] = None
        answer["own_defense_focus"]["radius_km"] = None
        answer["enemy_attack_axis"]["start"] = None
        answer["enemy_attack_axis"]["end"] = None
        answer["core_airspace"] = None
        self.assertIsNone(validate_analysis_json(
            json.dumps(answer, ensure_ascii=False), self.case()["case"]["prompt"])["core_airspace"])

    def test_non_blue_processed_snapshot_is_rejected(self):
        unsafe = {"scenario_name": "X", "scenario_time": "2021-05-05 09:00:00",
                  "situation": {"side": {"name": "红方", "guid": "red"},
                                "units": {"air": [{"guid": "secret"}]}, "contacts": {"air": []}}}
        with self.assertRaisesRegex(AnalysisError, "蓝方可见"):
            build_analysis_prompt(unsafe)

    def test_generate_keeps_bad_json_schema_for_human_negative_label(self):
        case_id = self.legacy_json_case()["case"]["id"]
        provider = self.store.save_provider({"name": "本机模拟", "base_url": "http://127.0.0.1:1/v1",
                                             "model": "mock-model", "api_key_env": ""})
        manager = GenerationManager(self.store)
        self.addCleanup(manager.close)
        with patch("dpo_workbench.providers.generate_response", return_value={
                "content": '{"wrong_schema":true}', "model": "mock-model", "metadata": {}}) as mocked:
            job_id = manager.start(case_id, provider["id"], 1)["job_id"]
            for _ in range(100):
                if manager.get(job_id)["status"] not in ("queued", "running"):
                    break
                time.sleep(.01)
        self.assertEqual(manager.get(job_id)["status"], "completed")
        self.assertTrue(mocked.call_args.kwargs["json_output"])
        candidate = self.store.get_case(case_id)["candidates"][0]
        self.assertEqual(candidate["content"], '{"wrong_schema":true}')
        self.assertFalse(candidate["metadata"]["analysis_schema_valid"])
        self.store.label_candidate(candidate["id"], {"label": "bad", "note": "证据不足"})
        self.assertEqual(self.store.get_case(case_id)["candidates"][0]["label"], "bad")

    def test_http_analysis_case_and_preview_routes_without_socket(self):
        handler = Handler.__new__(Handler)
        handler.server = SimpleNamespace(store=self.store)
        handler._guard = lambda mutation=False: True
        handler._body = lambda: {}
        handler._send = lambda data, status=200, **_kw: (status, data)
        handler.path = f"/api/snapshots/{self.snapshot['id']}/analysis-case"
        status, detail = handler._route("POST")
        self.assertEqual(status, 201)
        self.assertEqual(detail["context"]["template_id"], "situation_analysis_initial")
        self.assertEqual(detail["context"]["analysis_output_format"], "text")
        case_id = detail["case"]["id"]
        text_answer = ("【整体态势】\n己方与接触分处两侧。\n"
                       "【己方防御重心】\n中心：北纬18度，东经115度\n半径：35千米\n"
                       "【敌方可能进攻轴线】\n起点：北纬19度，东经117度\n终点：北纬18度，东经115度\n"
                       "【核心制空区】\n中心：北纬18.5度，东经116度\n半径：55千米")
        candidate = self.store.add_candidate(case_id, {"content": text_answer})["candidates"][0]
        handler.path = f"/api/cases/{case_id}/preview/{candidate['id']}"
        status, preview = handler._route("GET")
        self.assertEqual(status, 200)
        self.assertEqual(preview["analysis_output_format"], "text")
        self.assertIn("enemy_axis", {shape["id"] for shape in preview["shapes"]})
        self.assertIn("core_airspace", {shape["id"] for shape in preview["shapes"]})
        old = self.legacy_json_case()
        old_id = old["case"]["id"]
        old_candidate = self.store.add_candidate(old_id, {
            "content": json.dumps(good_answer(), ensure_ascii=False)})["candidates"][0]
        handler.path = f"/api/cases/{old_id}/preview/{old_candidate['id']}"
        status, old_preview = handler._route("GET")
        self.assertEqual(status, 200)
        self.assertEqual(old_preview["analysis_output_format"], "json")
        self.assertTrue(old_preview["schema_valid"])
        handler.server.manager = GenerationManager(self.store)
        self.addCleanup(handler.server.manager.close)
        handler.path = f"/api/candidates/{candidate['id']}"
        status, after_candidate = handler._route("DELETE")
        self.assertEqual(status, 200)
        self.assertEqual(after_candidate["candidates"], [])
        handler.path = f"/api/cases/{case_id}"
        status, after_case = handler._route("DELETE")
        self.assertEqual(status, 200)
        self.assertEqual(after_case["deleted_case_id"], case_id)
        self.assertEqual(after_case["snapshot_id"], self.snapshot["id"])

    def test_legacy_joint_template_removed_but_historical_case_readable(self):
        old = self.store.create_case({"prompt": "历史联合指挥输入"})
        with self.store.connect() as db:
            db.execute("INSERT INTO phase_templates VALUES (?,?,?,?,?,?)", (
                "demo_joint_initial", "联合指挥 · 初始 JSON", "旧系统", "旧指令", 1,
                "2025-01-01T00:00:00Z"))
            db.execute("INSERT INTO case_context VALUES (?,?,?,?,?,?,?)", (
                old["case"]["id"], self.snapshot["id"], "demo_joint_initial", 1,
                "联合指挥 · 初始 JSON", "旧指令", "legacy-hash"))
        reopened = ScenarioStore(self.temp.name)
        with reopened.connect() as db:
            self.assertIsNone(db.execute("SELECT id FROM phase_templates WHERE id='demo_joint_initial'").fetchone())
        self.assertNotIn("legacy_demo_joint_initial", {row["id"] for row in reopened.list_templates()})
        historical = reopened.get_case(old["case"]["id"])
        self.assertEqual(historical["case"]["prompt"], "历史联合指挥输入")
        self.assertEqual(historical["context"]["template_id"], "legacy_demo_joint_initial")


if __name__ == "__main__":
    unittest.main()
