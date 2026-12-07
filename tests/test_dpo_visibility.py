"""The DPO input must expose only blue-visible Mozi facts."""

from __future__ import annotations

import copy
import unittest

from dpo_workbench.visibility import (
    VisibilityError, filter_processed_situation, filter_raw_ws_situation, sanitize_situation,
)


class RawVisibilityTests(unittest.TestCase):
    def test_blue_color_survives_garbled_names_and_red_tree_is_removed(self):
        frame = {
            "ScenarioName": "WYP", "ScenarioGuid": "game-1",
            "CurrentTime": "2026-12-04 09:00:00", "ScenarioSimStartOrStop": 0,
            "enemyUnits": [{"id": "red-global"}], "private": {"red": "secret"},
            "side": [
                {"id": "red-side", "name": "�췽", "color": "#ff0000",
                 "activeUnits": [{"id": "red-fighter", "UnitType": "Aircraft"}],
                 "contacts": [{"id": "blue-sighting", "SideColor": "#ffffff"}]},
                {"id": "blue-side", "name": "����", "color": "#0000ff",
                 "activeUnits": [
                     {"id": "blue-ship", "name": "己舰", "UnitType": "Ship",
                      "Latitude": 21.1, "Longitude": 115.2,
                      "enemyUnits": [{"id": "red-nested"}],
                      "children": [
                          {"id": "blue-air", "UnitType": "Aircraft", "SideID": "blue-side"},
                          {"id": "red-child", "UnitType": "Aircraft", "SideID": "red-side"},
                      ]},
                 ],
                 "contacts": [
                     {"id": "detected-red", "UnitType": "Aircraft", "SideColor": "#ff0000",
                      "actualUnitId": "red-fighter", "Latitude": 22.5,
                      "hidden": {"redUnits": [{"id": "red-hidden"}]}},
                     {"id": "white-contact", "UnitType": "Ship", "SideColor": "#ffffff"},
                     {"id": "unmarked", "UnitType": "Ship", "actualUnitId": "red-unmarked"},
                     {"id": "blue-contact", "SideColor": "#ff0000", "actualUnitId": "blue-air"},
                 ]},
            ],
            "FightTree": [
                {"SideID": "red-side", "FightTree": [{"id": "red-tree"}]},
                {"SideID": "blue-side", "FightTree": [
                    {"id": "blue-group", "UnitType": "Group",
                     "children": [{"id": "blue-deck", "AirCraftInFacility": True},
                                  {"id": "red-deck", "SideColor": "#ff0000"}],
                     "redAssets": [{"id": "red-in-group"}]},
                ], "enemyInfo": "leak"},
            ],
        }
        original = copy.deepcopy(frame)
        visible = filter_raw_ws_situation(frame)
        self.assertEqual(frame, original)
        self.assertEqual(visible["ScenarioSimStartOrStop"], 0)
        self.assertEqual(len(visible["side"]), 1)
        self.assertEqual(visible["side"][0]["color"], "#0000ff")
        self.assertEqual([u["id"] for u in visible["side"][0]["activeUnits"]], ["blue-ship"])
        self.assertEqual([u["id"] for u in visible["side"][0]["activeUnits"][0]["children"]], ["blue-air"])
        self.assertEqual([c["id"] for c in visible["side"][0]["contacts"]], ["detected-red"])
        self.assertEqual(visible["side"][0]["contacts"][0]["actualUnitId"], "red-fighter")
        self.assertEqual([g["SideID"] for g in visible["FightTree"]], ["blue-side"])
        self.assertEqual([u["id"] for u in visible["FightTree"][0]["FightTree"][0]["children"]], ["blue-deck"])
        self.assertNotIn("red-fighter", str(visible["side"][0]["activeUnits"]))
        self.assertNotIn("red-global", str(visible))
        self.assertNotIn("red-hidden", str(visible))
        self.assertNotIn("red-in-group", str(visible))

    def test_contact_evidence_is_local_and_conflicts_fail_closed(self):
        frame = {"side": [{"id": "blue", "name": "蓝方", "activeUnits": [], "contacts": [
            {"id": "red-by-color", "SideColor": "#FF0000"},
            {"id": "red-by-flag", "isEnemy": True},
            {"id": "red-by-name", "SideName": "红方"},
            {"id": "conflicting-color", "SideColor": "#0000ff", "isEnemy": True},
            {"id": "conflicting-flag", "SideColor": "#ff0000", "IsEnemy": False},
            {"id": "neutral", "SideColor": "#ffffff"},
            {"id": "unknown", "actualUnitId": "opaque-guid"},
        ]}]}
        self.assertEqual([row["id"] for row in filter_raw_ws_situation(frame)["side"][0]["contacts"]],
                         ["red-by-color", "red-by-flag", "red-by-name"])

    def test_missing_blue_contacts_means_no_observed_targets(self):
        frame = {"side": [
            {"id": "blue", "name": "蓝方", "color": "#0000ff", "activeUnits": [{"id": "own-1"}]},
            {"id": "red", "name": "红方", "color": "#ff0000", "activeUnits": [{"id": "hidden-red"}],
             "contacts": [{"id": "red-sees-blue", "SideColor": "#0000ff"}]},
        ]}
        visible = filter_raw_ws_situation(frame)
        self.assertEqual(visible["side"][0]["contacts"], [])
        self.assertEqual([row["id"] for row in visible["side"][0]["activeUnits"]], ["own-1"])
        self.assertNotIn("hidden-red", str(visible))

    def test_ambiguous_side_or_missing_lists_raise(self):
        for frame in (
            {}, {"side": []},
            {"side": [{"id": "red", "name": "红方", "color": "#ff0000"}]},
            {"side": [{"id": "a", "name": "蓝方", "activeUnits": [], "contacts": []},
                      {"id": "b", "name": "蓝方", "activeUnits": [], "contacts": []}]},
            {"side": [{"id": "a", "name": "蓝方", "activeUnits": [], "contacts": {}}]},
            {"side": [{"id": "a", "name": "蓝方", "activeUnits": {}, "contacts": []}]},
        ):
            with self.subTest(frame=frame), self.assertRaises(VisibilityError):
                filter_raw_ws_situation(frame)


class ProcessedVisibilityTests(unittest.TestCase):
    def test_preserves_units_contacts_and_removes_privileged_keys_recursively(self):
        data = {
            "scenario": {"name": "WYP", "start_time": "2026-12-04 09:00:00"},
            "units": {"air": [{"guid": "blue-air", "name": "飞机",
                                "enemyLoadout": {"weapons": ["hidden"]}}], "navy": []},
            "contacts": {"air": [{"guid": "seen-red", "name": "已探测飞机"}], "sea": []},
            "known_enemy_airfields": [{"site_id": "secret-airfield"}],
            "_review_enemy_units": [{"guid": "all-red"}],
            "_review_contacts": [{"guid": "stale-red"}],
            "operational_rules": {"core_airspace_policy": {"radius_km": 50},
                                  "known_enemy_carriers": [{"guid": "secret-carrier"}],
                                  "redUnits": [{"guid": "secret-red"}]},
        }
        original = copy.deepcopy(data)
        result = filter_processed_situation(data)
        self.assertEqual(data, original)
        self.assertEqual(result["units"]["air"][0]["guid"], "blue-air")
        self.assertEqual(result["contacts"]["air"][0]["guid"], "seen-red")
        self.assertEqual(result["scenario"], data["scenario"])
        self.assertEqual(result["operational_rules"]["core_airspace_policy"], {"radius_km": 50})
        for secret in ("secret-airfield", "all-red", "stale-red", "secret-carrier", "secret-red", "hidden"):
            self.assertNotIn(secret, str(result))

    def test_processed_explicit_side_and_contact_conflicts_are_removed(self):
        state = {
            "side": {"guid": "blue-side", "name": "蓝方"},
            "units": {"air": [
                {"guid": "own-1", "name": "己方飞机"},
                {"guid": "own-2", "side_guid": "blue-side",
                 "children": [{"guid": "own-child", "SideID": "blue-side"},
                              {"guid": "red-child", "SideID": "red-side"}]},
                {"guid": "red-1", "side_guid": "red-side"},
                {"guid": "red-2", "SideColor": "#ff0000"},
            ]},
            "contacts": {"air": [
                {"guid": "red-visible", "name": "敌机"},  # Collector provenance, no color.
                {"guid": "red-marked", "SideColor": "#ff0000", "actual_unit_guid": "red-real"},
                {"guid": "neutral", "SideColor": "#ffffff"},
                {"guid": "blue", "SideColor": "#ff0000", "actual_unit_guid": "own-1"},
                {"guid": "blue-by-side", "SideID": "blue-side"},
                {"guid": "false-enemy", "isEnemy": False},
            ]},
        }
        result = filter_processed_situation(state)
        self.assertEqual([row["guid"] for row in result["units"]["air"]], ["own-1", "own-2"])
        self.assertEqual([row["guid"] for row in result["units"]["air"][1]["children"]], ["own-child"])
        self.assertEqual([row["guid"] for row in result["contacts"]["air"]], ["red-visible", "red-marked"])
        self.assertEqual(result["contacts"]["air"][1]["actual_unit_guid"], "red-real")

    def test_malformed_processed_schema_fails_closed(self):
        for value in (None, {}, {"units": {}, "contacts": []}, {"units": [], "contacts": {}}):
            with self.subTest(value=value), self.assertRaises(VisibilityError):
                filter_processed_situation(value)

    def test_public_dispatch_rejects_uncertain_mozi_and_preserves_other_games(self):
        processed = {"units": {"air": []}, "contacts": {"air": []}}
        raw = {"side": [{"id": "blue", "name": "蓝方", "activeUnits": [], "contacts": []}]}
        self.assertEqual(sanitize_situation(processed), processed)
        self.assertEqual(sanitize_situation(raw)["side"][0]["id"], "blue")
        generic = {"CurrentTime": "2026-12-04", "inventory": {"ore": 5}}
        self.assertEqual(sanitize_situation(generic), generic)
        self.assertIsNot(sanitize_situation(generic), generic)
        self.assertEqual(sanitize_situation({"units": []}), {"units": []})
        for value in ([], {"side": [], "units": {}, "contacts": {}}, {"units": {}}):
            with self.subTest(value=value), self.assertRaises(VisibilityError):
                sanitize_situation(value)


if __name__ == "__main__":
    unittest.main()
