"""Text analysis keeps old JSON cases intact and maps only explicit coordinates."""

import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dpo_workbench.analysis_agent import (ANALYSIS_INSTRUCTION, ANALYSIS_SYSTEM,
    LEGACY_ANALYSIS_INSTRUCTION, LEGACY_ANALYSIS_SYSTEM, build_analysis_prompt)
from dpo_workbench.providers import GenerationManager
from dpo_workbench.review_map import build_analysis_text_map
from dpo_workbench.scenario_store import ScenarioStore
from dpo_workbench.server import Handler
from dpo_workbench.store import Store


def situation():
    return {"ScenarioName": "游戏关卡", "ScenarioGuid": "level-1",
            "CurrentTime": "2021-05-05 09:00:00", "StartTime": "2021-05-05 09:00:00",
            "side": [
                {"id": "red", "name": "红方", "color": "#ff0000", "activeUnits": [
                    {"id": "hidden-red", "name": "未探测目标", "Latitude": 30, "Longitude": 120}]},
                {"id": "blue", "name": "蓝方", "color": "#0000ff", "activeUnits": [
                    {"id": "blue-1", "name": "己方单元", "Latitude": 18, "Longitude": 115}],
                 "contacts": [{"id": "seen-red", "name": "已探测接触", "SideColor": "#ff0000",
                               "Latitude": 19, "Longitude": 117}]}]}


TEXT_ANSWER = """【整体态势】
己方单元位于西南，已探测接触位于东北。只凭一次位置不能确认运动趋势。

【己方防御重心】
依据己方单元的位置提出候选范围，仍需人工复核。
中心：北纬18度，东经115度
半径：30千米

【敌方可能进攻轴线】
该方向只是接触与己方的相对连线，不是已确认航迹。
起点：北纬19度，东经117度
终点：北纬18度，东经115度

【核心制空区】
依据已探测接触与己方位置提出候选，仍有不确定性。
中心：北纬18.5度，东经116度
半径：55千米"""


class TextAnalysisBackendTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = ScenarioStore(self.temp.name)
        self.snapshot = self.store.add_snapshot({"situation": situation()})["snapshot"]

    def test_new_case_freezes_text_contract_and_old_json_case_stays_json(self):
        old_prompt = build_analysis_prompt(self.snapshot, LEGACY_ANALYSIS_INSTRUCTION)
        old = Store.create_case(self.store, {"prompt": old_prompt,
            "system_prompt": LEGACY_ANALYSIS_SYSTEM, "tags": ["角色:situation_analysis"]})
        old_id = old["case"]["id"]
        with self.store.connect() as db:
            db.execute("INSERT INTO case_context VALUES (?,?,?,?,?,?,?)", (
                old_id, self.snapshot["id"], "situation_analysis_initial", 1,
                "态势分析 · 初始阶段", LEGACY_ANALYSIS_INSTRUCTION, "legacy-group"))
        fresh = self.store.create_analysis_case(self.snapshot["id"], {
            "instruction": LEGACY_ANALYSIS_INSTRUCTION})
        self.assertNotEqual(old_id, fresh["case"]["id"])
        self.assertEqual(fresh["case"]["system_prompt"], ANALYSIS_SYSTEM)
        self.assertIn("输出格式:纯文本", fresh["case"]["tags"])
        self.assertEqual(fresh["context"]["analysis_output_format"], "text")
        self.assertEqual(self.store.get_case(old_id)["context"]["analysis_output_format"], "json")
        listed = {row["id"]: row for row in self.store.list_cases()}
        self.assertEqual(listed[old_id]["context"]["analysis_output_format"], "json")
        self.assertEqual(listed[fresh["case"]["id"]]["context"]["analysis_output_format"], "text")

    def test_only_untouched_builtin_template_migrates_and_new_case_stays_text(self):
        with self.store.connect() as db:
            db.execute("UPDATE phase_templates SET system_prompt=?,instruction=?,version=1 "
                       "WHERE id='situation_analysis_initial'", (
                           LEGACY_ANALYSIS_SYSTEM, LEGACY_ANALYSIS_INSTRUCTION))
        reopened = ScenarioStore(self.temp.name)
        template = next(item for item in reopened.list_templates()
                        if item["id"] == "situation_analysis_initial")
        self.assertEqual((template["system_prompt"], template["instruction"], template["version"]),
                         (ANALYSIS_SYSTEM, ANALYSIS_INSTRUCTION, 2))
        with reopened.connect() as db:
            db.execute("UPDATE phase_templates SET system_prompt=?,version=3 "
                       "WHERE id='situation_analysis_initial'", ("请只返回 JSON",))
        customized = ScenarioStore(self.temp.name)
        template = next(item for item in customized.list_templates()
                        if item["id"] == "situation_analysis_initial")
        self.assertEqual(template["system_prompt"], "请只返回 JSON")
        self.assertEqual(customized.create_analysis_case(self.snapshot["id"])["case"]["system_prompt"],
                         ANALYSIS_SYSTEM)

    def test_text_generation_does_not_request_json_mode(self):
        case_id = self.store.create_analysis_case(self.snapshot["id"])["case"]["id"]
        provider = self.store.save_provider({"name": "本机模拟", "base_url": "http://127.0.0.1:1/v1",
                                             "model": "mock-model", "api_key_env": ""})
        manager = GenerationManager(self.store)
        self.addCleanup(manager.close)
        with patch("dpo_workbench.providers.generate_response", return_value={
                "content": TEXT_ANSWER, "model": "mock-model", "metadata": {}}) as mocked:
            job_id = manager.start(case_id, provider["id"], 1)["job_id"]
            for _ in range(100):
                if manager.get(job_id)["status"] not in ("queued", "running"):
                    break
                time.sleep(.01)
        self.assertEqual(manager.get(job_id)["status"], "completed")
        self.assertFalse(mocked.call_args.kwargs["json_output"])
        candidate = self.store.get_case(case_id)["candidates"][0]
        self.assertEqual(candidate["content"], TEXT_ANSWER)
        self.assertEqual(candidate["metadata"]["analysis_output_format"], "text")
        self.assertNotIn("analysis_schema_valid", candidate["metadata"])

    def test_text_preview_draws_only_explicit_valid_geometry(self):
        case_id = self.store.create_analysis_case(self.snapshot["id"])["case"]["id"]
        candidate = self.store.add_candidate(case_id, {"content": TEXT_ANSWER})["candidates"][0]
        handler = Handler.__new__(Handler)
        handler.server = SimpleNamespace(store=self.store)
        handler._guard = lambda mutation=False: True
        handler._send = lambda data, status=200, **_kw: (status, data)
        handler.path = f"/api/cases/{case_id}/preview/{candidate['id']}"
        status, preview = handler._route("GET")
        self.assertEqual(status, 200)
        self.assertEqual(preview["analysis_output_format"], "text")
        self.assertEqual([(row["id"], row["category"]) for row in preview["shapes"]], [
            ("defense_focus", "defense_focus"), ("enemy_axis", "attack_axis"),
            ("core_airspace", "core_airspace")])
        self.assertNotIn("hidden-red", json.dumps(preview, ensure_ascii=False))

    def test_missing_or_invalid_text_coordinates_are_not_deduced(self):
        preview = build_analysis_text_map("【核心制空区】\n中心：无法定位\n半径：无法确定",
                                          self.snapshot["situation"])
        self.assertEqual(preview["shapes"], [])
        self.assertTrue(any("未绘制候选区域" in warning for warning in preview["warnings"]))
        signed = build_analysis_text_map("【核心制空区】\n中心：南纬12.5度，西经42.25度\n半径：60千米",
                                         self.snapshot["situation"])
        self.assertEqual(signed["shapes"][0]["center"], {"lat": -12.5, "lon": -42.25})
        malformed = build_analysis_text_map("【核心制空区】\n中心：北纬100度，东经116度\n半径：60千米",
                                            self.snapshot["situation"])
        self.assertEqual(malformed["shapes"], [])

    def test_inline_recommended_airspace_draws_explicit_circle(self):
        answer = ("推荐空域中心：纬度16.900000、经度113.100000，"
                  "参考作用半径：150千米。\n"
                  "选取依据：该空域位于已知威胁方向。")
        preview = build_analysis_text_map(answer, self.snapshot["situation"])
        self.assertEqual(preview["shapes"], [{
            "id": "core_airspace", "name": "候选核心空域", "kind": "circle",
            "center": {"lat": 16.9, "lon": 113.1}, "radius_km": 150.0,
            "style": "proposed", "category": "core_airspace"}])
        self.assertFalse(any("未绘制候选区域" in warning for warning in preview["warnings"]))

    def test_inline_airspace_requires_explicit_radius_and_valid_bounds(self):
        missing_radius = build_analysis_text_map(
            "推荐空域中心：纬度16.9、经度113.1。", self.snapshot["situation"])
        self.assertEqual(missing_radius["shapes"], [])
        bare_center = build_analysis_text_map(
            "中心：纬度16.9、经度113.1，参考作用半径：150千米。",
            self.snapshot["situation"])
        self.assertEqual(bare_center["shapes"], [])
        invalid = build_analysis_text_map(
            "推荐空域中心：纬度96、经度113.1，参考作用半径：150千米。",
            self.snapshot["situation"])
        self.assertEqual(invalid["shapes"], [])


if __name__ == "__main__":
    unittest.main()
