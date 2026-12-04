"""Read-only review geometry must use only saved, visible evidence."""

import json
from pathlib import Path
import sys
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dpo_workbench.review_map import build_review_map


def raw_frame():
    return {"side": [
        {"id": "red", "name": "红方", "activeUnits": [
            {"id": "red-secret", "name": "敌方未探测飞机", "UnitType": "Aircraft",
             "Latitude": 20.0, "Longitude": 119.0}], "contacts": []},
        {"id": "blue", "name": "蓝方", "activeUnits": [
            {"id": "blue-group", "name": "编队", "UnitType": "Group", "children": [
                {"id": "Air-1", "name": "己方战机", "UnitType": "Aircraft",
                 "Latitude": 18.1, "Longitude": 115.2}]}],
         "contacts": [
             {"id": "red-seen", "name": "已探测目标", "UnitType": "Aircraft",
              "SideColor": "#ff0000", "Latitude": 19.0, "Longitude": 116.0},
             {"id": "blue-echo", "name": "己方回波", "UnitType": "Aircraft",
              "SideColor": "#0000ff", "Latitude": 18.2, "Longitude": 115.3},
             {"id": "unknown-echo", "name": "未知回波", "UnitType": "Aircraft",
              "Latitude": 18.3, "Longitude": 115.4},
             {"id": "own-resolved", "name": "己方已识别", "UnitType": "Aircraft",
              "SideColor": "#ff0000", "actualUnitId": "Air-1",
              "Latitude": 18.1, "Longitude": 115.2}]}],
        "FightTree": [
            {"SideID": "red", "FightTree": [{"id": "red-parked", "name": "敌方停场飞机",
                                                  "UnitType": "Aircraft", "Latitude": 20, "Longitude": 120}]},
            {"SideID": "blue", "FightTree": [{"id": "blue-parked", "name": "己方停场飞机",
                                                   "UnitType": "Aircraft", "Latitude": 18.5, "Longitude": 115.5}]}]}


class ReviewMapTests(unittest.TestCase):
    def test_core_airspace_circle_is_exact_candidate_geometry(self):
        candidate = {"service": "joint", "summary": "核心空域建议", "core_airspace": {
            "center": {"lat": 18.75, "lon": 115.125}, "radius_km": 85,
            "basis": "依已知态势设定"}}
        preview = build_review_map("```json\n" + json.dumps(candidate) + "\n```", raw_frame())
        self.assertTrue(preview["valid_json"])
        self.assertEqual(preview["shapes"], [{
            "id": "core_airspace", "name": "候选核心空域", "kind": "circle",
            "center": {"lat": 18.75, "lon": 115.125}, "radius_km": 85.0,
            "style": "proposed", "category": "core_airspace"}])
        self.assertEqual(preview["decision"]["core_basis"], "依已知态势设定")

    def test_selected_aircraft_resolves_from_nested_blue_units_and_explicit_polygon(self):
        points = [{"lat": 18, "lon": 115}, {"lat": 19, "lon": 116},
                  {"lat": 18.2, "lon": 117}]
        candidate = {"service": "air", "skill_calls": [{
            "skill_id": "air.combat_patrol", "mission_name": "东部巡逻",
            "unit_guids": ["{AIR-1}"], "target_contact_guids": ["red-seen"],
            "area": {"points": points}}]}
        preview = build_review_map(json.dumps(candidate), raw_frame())
        task = preview["assignments"][0]
        self.assertEqual(task["units"], [{"guid": "{AIR-1}", "name": "己方战机",
                                           "lat": 18.1, "lon": 115.2, "found": True}])
        self.assertEqual(task["area_status"], "explicit")
        self.assertEqual(preview["shapes"], [{"id": "call-0", "name": "东部巡逻",
                                              "kind": "polygon", "points": points,
                                              "style": "proposed"}])
        roles = {row["id"]: row["role"] for row in preview["markers"]}
        self.assertEqual(roles["Air-1"], "selected_unit")
        self.assertEqual(roles["red-seen"], "selected_target")

    def test_pattern_does_not_invent_polygon_or_circle(self):
        candidate = {"skill_calls": [{"skill_id": "air.cap", "mission_name": "防空",
                                      "unit_guids": ["Air-1"],
                                      "area": {"pattern": "fleet_outer_ring",
                                               "bearing_deg": 35}}]}
        preview = build_review_map(json.dumps(candidate), raw_frame())
        self.assertEqual(preview["shapes"], [])
        self.assertEqual(preview["assignments"][0]["area_status"], "pattern")
        self.assertEqual(preview["assignments"][0]["pattern"], "fleet_outer_ring")
        self.assertIn("尚未计算实际顶点", preview["assignments"][0]["area_summary"])

    def test_unknown_guid_is_flagged_and_no_location_is_fabricated(self):
        candidate = {"skill_calls": [{"mission_name": "未知飞机任务", "unit_guids": ["missing"],
                                      "area": {"existing_area_guid": "old-area"}}]}
        preview = build_review_map(json.dumps(candidate), raw_frame())
        task = preview["assignments"][0]
        self.assertEqual(task["units"][0], {"guid": "missing", "name": "快照中未找到",
                                             "lat": None, "lon": None, "found": False})
        self.assertEqual(task["area_status"], "pattern")
        self.assertEqual(preview["shapes"], [])
        self.assertTrue(any("missing" in warning for warning in preview["warnings"]))

    def test_raw_frame_hides_red_inventory_and_non_red_blue_contacts(self):
        preview = build_review_map("{}", raw_frame())
        self.assertEqual({row["id"] for row in preview["markers"]},
                         {"Air-1", "blue-parked", "red-seen"})
        self.assertEqual({row["side"] for row in preview["markers"] if row["id"] == "red-seen"},
                         {"contact"})

    def test_blue_color_identifies_side_when_names_are_garbled(self):
        frame = raw_frame()
        frame["side"][0]["name"] = "涓柟"
        frame["side"][0]["color"] = "#ff0000"
        frame["side"][1]["name"] = "钃濇柟"
        frame["side"][1]["color"] = "#0000FF"
        preview = build_review_map("{}", frame)
        self.assertEqual({row["id"] for row in preview["markers"]},
                         {"Air-1", "blue-parked", "red-seen"})

    def test_malformed_and_nonfinite_json_are_safe(self):
        for content in ("{oops", '{"core_airspace":{"center":{"lat":NaN,"lon":1},"radius_km":3}}',
                        '{"number":1e400}',
                        '"string"', "{" + " " * (256 * 1024) + "}"):
            with self.subTest(content=content[:20]):
                preview = build_review_map(content, raw_frame())
                self.assertFalse(preview["valid_json"])
                self.assertEqual(preview["shapes"], [])
                self.assertEqual(preview["assignments"], [])
                self.assertTrue(preview["error"])

    def test_converted_snapshot_uses_only_units_and_visible_contacts(self):
        snapshot = {"side": {"guid": "blue", "name": "蓝方"},
                    "units": {"air": [{"guid": "friendly", "name": "己方机", "lat": 20, "lon": 120}]},
                    "contacts": {"air": [{"guid": "observed", "name": "已探测", "lat": 21, "lon": 121}]},
                    "_review_enemy_units": [{"guid": "global-red", "lat": 22, "lon": 122}]}
        preview = build_review_map("{}", snapshot)
        self.assertEqual({row["id"] for row in preview["markers"]}, {"friendly", "observed"})

    def test_analysis_geometry_distinguishes_focus_axis_and_core(self):
        candidate = {"overall_situation": {"assessment": "己方西侧集中", "evidence": [],
                                            "uncertainty": "仅见当前接触"},
                     "own_defense_focus": {"assessment": "防御重心", "center": {"lat": 18.5, "lon": 115.5},
                                           "radius_km": 30, "evidence": [], "uncertainty": "半径待复核"},
                     "enemy_attack_axis": {"assessment": "可能向西", "start": {"lat": 19, "lon": 117},
                                           "end": {"lat": 18, "lon": 115}, "evidence": [],
                                           "uncertainty": "由已探测目标估计"},
                     "core_airspace": {"center": {"lat": 18.8, "lon": 116.1},
                                       "radius_km": 65, "basis": "相对位置", "evidence": [],
                                       "uncertainty": "仅作候选"}}
        preview = build_review_map(json.dumps(candidate, ensure_ascii=False), raw_frame())
        self.assertEqual(preview["analysis"]["overall_situation"], candidate["overall_situation"])
        self.assertEqual([(shape["id"], shape["kind"], shape["category"])
                          for shape in preview["shapes"]], [
            ("defense_focus", "circle", "defense_focus"),
            ("enemy_axis", "line", "attack_axis"),
            ("core_airspace", "circle", "core_airspace")])
        self.assertEqual(preview["shapes"][1]["points"], [candidate["enemy_attack_axis"]["start"],
                                                            candidate["enemy_attack_axis"]["end"]])

    def test_analysis_unknown_geometry_is_not_invented(self):
        candidate = {"overall_situation": {"assessment": "资料不足"},
                     "own_defense_focus": {"center": {"lat": 18, "lon": 115}, "radius_km": None},
                     "enemy_attack_axis": {"start": None, "end": None},
                     "core_airspace": None}
        preview = build_review_map(json.dumps(candidate), raw_frame())
        self.assertEqual(preview["shapes"], [])
        self.assertEqual([row["id"] for row in preview["markers"] if row["side"] == "analysis"],
                         ["defense_focus"])


if __name__ == "__main__":
    unittest.main()
