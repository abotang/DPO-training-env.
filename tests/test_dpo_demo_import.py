"""Demo calls with the same input should be comparable and safe to reimport."""

from pathlib import Path
import tempfile
import unittest

from dpo_workbench.scenario_store import ScenarioStore


class DemoImportTests(unittest.TestCase):
    def test_joint_case_freezes_exact_json_messages_and_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            store = ScenarioStore(Path(folder))
            snapshot = store.add_snapshot({"situation": {
                "CurrentTime": "2026-01-01T00:00:00Z", "side": [
                    {"id": "b", "name": "蓝方", "color": "#0000ff",
                     "activeUnits": [], "contacts": []},
                    {"id": "r", "name": "红方", "color": "#ff0000",
                     "activeUnits": [{"id": "hidden"}], "contacts": []},
                ]}})["snapshot"]
            user_json = '{"objective":"test","situation":{"units":{},"contacts":{}}}'
            first = store.create_demo_joint_case(snapshot["id"], "phase_initial", "开局任务",
                                                 "joint system", user_json)
            second = store.create_demo_joint_case(snapshot["id"], "phase_initial", "开局任务",
                                                  "joint system", user_json)
            self.assertEqual(first["case"]["id"], second["case"]["id"])
            self.assertEqual(first["case"]["system_prompt"], "joint system")
            self.assertEqual(first["case"]["prompt"], user_json)
            self.assertEqual(first["context"]["snapshot_id"], snapshot["id"])
            self.assertEqual(first["case"]["tags"][:2], ["角色:joint", "演示协议"])

    def test_same_input_collects_candidates_and_call_ids_are_idempotent(self):
        with tempfile.TemporaryDirectory() as folder:
            store = ScenarioStore(Path(folder))
            def item(call, answer):
                return {"title": "联合指挥", "system_prompt": "只返回 JSON",
                        "prompt": '{"situation":{"units":{},"contacts":{}}}',
                        "tags": ["角色:joint"],
                        "candidates": [{"content": answer, "source": "demo_trace",
                                        "model": "teacher", "metadata": {
                                            "session_id": "s1", "call_id": call,
                                        }}]}
            records = [item("a", '{"version":1,"core_airspace":null}'),
                       item("b", '{"version":1,"core_airspace":{"radius_km":20}}')]
            first = store.import_demo_trace_items(records)
            self.assertEqual((first["imported"], first["new_cases"]), (2, 1))
            detail = store.get_case(first["case_ids"][0])
            self.assertEqual(len(detail["candidates"]), 2)
            second = store.import_demo_trace_items(records)
            self.assertEqual(second["already_imported"], 2)
            self.assertEqual((second["imported"], second["new_cases"]), (0, 0))


if __name__ == "__main__":
    unittest.main()
