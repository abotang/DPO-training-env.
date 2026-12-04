"""Demo trace import preserves the actual prompt and excludes global red state."""

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dpo_workbench.demo_trace import (DemoTraceError, MAX_EVENTS, MAX_TRACE_BYTES,
                                      parse_demo_trace, scan_demo_trace)
from dpo_workbench.store import Store


def input_event(call_id="call-1", *, agent="joint", context=None, session="s1",
                visibility_scope="blue_observed_only"):
    if context is None:
        context = {"objective": "制定任务", "situation": {
            "side": {"name": "蓝方", "guid": "blue"},
            "scenario": {"start_time": "2021-05-05 09:00:00"},
            "units": {"air": [{"guid": "blue-air", "name": "己方机"}]},
            "contacts": {"air": [{"guid": "seen-red", "name": "已探测目标"}]}}}
    event = {"session_id": session, "call_id": call_id, "cycle": 1, "attempt": 1,
            "agent": agent, "event": "input", "model": "demo-model",
            "input": {"system": "按当前态势分配任务。", "context": context}}
    if visibility_scope is not None:
        event["visibility_scope"] = visibility_scope
    return event


def output_event(call_id="call-1", *, agent="joint", raw='{"service":"joint"}', session="s1"):
    return {"session_id": session, "call_id": call_id, "cycle": 1, "attempt": 1,
            "agent": agent, "event": "output", "model": "demo-model", "raw_output": raw,
            "output": {"service": agent}}


class DemoTraceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.events = Path(self.temp.name) / "events.jsonl"

    def write(self, rows):
        with self.events.open("w", encoding="utf-8", newline="\n") as stream:
            for row in rows:
                stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")

    def test_exact_messages_raw_output_and_store_import(self):
        source = input_event()
        raw = '{"service":"joint","core_airspace":{"center":{"lat":18,"lon":115}}}'
        self.write([source, output_event(raw=raw)])
        items = parse_demo_trace(self.events)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["system_prompt"], source["input"]["system"])
        self.assertEqual(item["prompt"], json.dumps(source["input"]["context"],
                                                   ensure_ascii=False, allow_nan=False,
                                                   separators=(",", ":")))
        self.assertEqual(item["tags"], ["角色:joint", "游戏时间:2021-05-05 09:00:00"])
        self.assertEqual(item["candidates"][0]["content"], raw)
        self.assertEqual(item["candidates"][0]["source"], "demo_trace")
        self.assertEqual(item["candidates"][0]["model"], "demo-model")
        result = Store(Path(self.temp.name) / "db").import_items(items)
        self.assertEqual(result["imported"], 1)

    def test_component_uses_memory_game_time(self):
        context = {"own_units": [{"guid": "blue-1", "name": "己方机"}],
                   "contacts": {"air": [{"guid": "observed"}]},
                   "situation_memory": {"last_sim_time": "2021-05-05 09:03:07"}}
        self.write([input_event(agent="component_air", context=context),
                    output_event(agent="component_air")])
        item = parse_demo_trace(self.events)[0]
        self.assertEqual(item["tags"], ["角色:component_air", "游戏时间:2021-05-05 09:03:07"])
        self.assertEqual(item["prompt"], json.dumps(context, ensure_ascii=False,
                                                   allow_nan=False, separators=(",", ":")))

    def test_privileged_joint_and_nested_component_fields_are_rejected(self):
        base = input_event()["input"]["context"]
        unsafe_contexts = []
        for field, value in (("known_enemy_airfields", [{"name": "SECRET-AIRFIELD"}]),
                             ("_review_enemy_units", []),
                             ("side", [{"name": "蓝方"}, {"name": "红方", "activeUnits": []}]),
                             ("red_units", [{"id": "hidden"}]),
                             ("FightTree", [])):
            context = copy.deepcopy(base)
            context["situation"][field] = value
            unsafe_contexts.append(context)
        red_side = copy.deepcopy(base)
        red_side["situation"]["side"] = {"name": "红方", "guid": "red"}
        unsafe_contexts.append(red_side)
        component = {"situation_memory": {"last_sim_time": "2021-05-05 09:00:00"},
                     "friendly_context": {"navy": []},
                     "operational_rules": {"nested": {"known_enemy_airfields": [{"name": "SECRET"}]}}}
        unsafe_contexts.append(component)
        rows = []
        for index, context in enumerate(unsafe_contexts):
            role = "component_navy" if index == len(unsafe_contexts) - 1 else "joint"
            rows.extend([input_event(f"c-{index}", agent=role, context=context),
                         output_event(f"c-{index}", agent=role)])
        self.write(rows)
        report = scan_demo_trace(self.events)
        self.assertEqual(report["items"], [])
        self.assertEqual(report["skipped"]["privileged_context"], len(unsafe_contexts))
        self.assertNotIn("SECRET", json.dumps(report, ensure_ascii=False))

    def test_red_marked_unit_and_scenario_layout_are_rejected(self):
        base = input_event()["input"]["context"]
        red = copy.deepcopy(base)
        red["situation"]["units"]["air"].append(
            {"guid": "red-hidden", "name": "未探测", "SideColor": "#ff0000"})
        layout = copy.deepcopy(base)
        layout["core_axis_candidates"] = [{"source": "scenario_layout", "lat": 22}]
        self.write([input_event("red", context=red), output_event("red"),
                    input_event("layout", context=layout), output_event("layout")])
        report = scan_demo_trace(self.events)
        self.assertEqual(report["items"], [])
        self.assertEqual(report["skipped"]["privileged_context"], 2)

    def test_visibility_scope_is_required_even_for_indirect_component_text(self):
        context = {"situation_memory": {"last_sim_time": "2021-05-05 09:00:00"},
                   "joint_directive": {"situation_assessment": "SECRET-RED-AIRFIELD"}}
        no_marker = input_event("old", agent="component_air", context=context,
                                visibility_scope=None)
        in_context = input_event("attested", agent="component_air", context={
            "situation_memory": {"last_sim_time": "2021-05-05 09:00:00"},
            "contacts": {"air": [{"guid": "observed"}]},
            "visibility_scope": "blue_observed_only"}, visibility_scope=None)
        self.write([no_marker, output_event("old", agent="component_air"),
                    in_context, output_event("attested", agent="component_air")])
        report = scan_demo_trace(self.events)
        self.assertEqual(report["skipped"]["unverified_visibility"], 1)
        self.assertEqual(len(report["items"]), 1)
        self.assertEqual(report["items"][0]["candidates"][0]["metadata"]["call_id"], "attested")

    def test_bad_json_retry_and_mismatched_role_are_skipped(self):
        retry = {"session_id": "s1", "call_id": "retry", "event": "format_retry",
                 "retry_system": "changed prompt"}
        self.write([input_event("bad"), output_event("bad", raw="NaN"),
                    input_event("retry"), retry, output_event("retry"),
                    input_event("mismatch"), output_event("mismatch", agent="component_air")])
        report = scan_demo_trace(self.events)
        self.assertEqual(report["items"], [])
        self.assertEqual(report["skipped"]["invalid_output"], 1)
        self.assertEqual(report["skipped"]["format_retry"], 1)
        self.assertEqual(report["skipped"]["role_mismatch"], 1)

    def test_duplicate_prompt_answer_and_call_are_not_imported_twice(self):
        self.write([input_event("first"), output_event("first"),
                    input_event("second"), output_event("second"),
                    input_event("first"), output_event("first")])
        report = scan_demo_trace(self.events)
        self.assertEqual(len(report["items"]), 1)
        self.assertEqual(report["skipped"]["duplicate_item"], 1)
        self.assertGreaterEqual(report["skipped"]["duplicate_call"], 1)

    def test_limits_are_bounded_and_report_truncation(self):
        self.assertEqual(MAX_TRACE_BYTES, 8 * 1024 * 1024)
        self.assertEqual(MAX_EVENTS, 1000)
        self.write([{"event": "audit"}, input_event(), output_event()])
        report = scan_demo_trace(self.events, max_events=2)
        self.assertEqual(report["items"], [])
        self.assertTrue(report["truncated"])
        self.assertEqual(report["scanned_events"], 2)
        with self.assertRaises(DemoTraceError):
            scan_demo_trace(self.events, max_bytes=MAX_TRACE_BYTES + 1)
        with self.assertRaises(DemoTraceError):
            parse_demo_trace(Path(self.temp.name) / "missing.jsonl")

    def test_from_end_keeps_latest_complete_pair_with_event_limit(self):
        self.write([input_event("old"), output_event("old", raw='{"version":"old"}'),
                    input_event("latest"), output_event("latest", raw='{"version":"latest"}')])
        first = scan_demo_trace(self.events, max_events=2)
        latest = scan_demo_trace(self.events, max_events=2, from_end=True)
        self.assertEqual(first["items"][0]["candidates"][0]["content"], '{"version":"old"}')
        self.assertEqual(latest["items"][0]["candidates"][0]["content"], '{"version":"latest"}')
        self.assertEqual(latest["scanned_events"], 2)
        self.assertTrue(latest["truncated"])
        self.assertEqual(parse_demo_trace(self.events, max_events=2, from_end=True), latest["items"])

    def test_from_end_reads_entire_small_file_without_truncation(self):
        self.write([input_event(), output_event()])
        report = scan_demo_trace(self.events, from_end=True)
        self.assertEqual(len(report["items"]), 1)
        self.assertEqual(report["scanned_events"], 2)
        self.assertFalse(report["truncated"])

    def test_from_end_discards_partial_first_line_and_pairs_tail(self):
        older = input_event("older")
        older["input"]["context"]["padding"] = "x" * 300
        old_line = (json.dumps(older, ensure_ascii=False) + "\n").encode("utf-8")
        new_input = (json.dumps(input_event("tail"), ensure_ascii=False) + "\n").encode("utf-8")
        new_output = json.dumps(output_event("tail", raw='{"tail":true}'), ensure_ascii=False).encode("utf-8")
        self.events.write_bytes(old_line + new_input + new_output)  # Valid final line without newline.
        budget = len(new_input) + len(new_output) + 12
        report = scan_demo_trace(self.events, max_bytes=budget, from_end=True)
        self.assertEqual(len(report["items"]), 1)
        self.assertEqual(report["items"][0]["candidates"][0]["content"], '{"tail":true}')
        self.assertEqual(report["scanned_events"], 2)
        self.assertLessEqual(report["bytes_read"], budget)
        self.assertTrue(report["truncated"])
        self.assertNotIn("invalid_event", report["skipped"])

    def test_from_end_invalid_argument_has_fixed_error(self):
        self.write([input_event(), output_event()])
        with self.assertRaisesRegex(DemoTraceError, "日志读取上限无效"):
            scan_demo_trace(self.events, from_end="yes")


if __name__ == "__main__":
    unittest.main()
