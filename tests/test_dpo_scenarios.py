"""Snapshot clocks, frozen phase prompts and grouped DPO export invariants."""
import json
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from dpo_workbench.scenario_store import (
    DEFAULT_INSTRUCTION, DEFAULT_MIDDLEWARE, DEFAULT_SYSTEM, LEGACY_DEFAULT_INSTRUCTION,
    LEGACY_DEFAULT_SYSTEM, MAX_SNAPSHOT_CHARS, ScenarioStore,
)
from dpo_workbench.store import NotFound, Store, ValidationError
from dpo_workbench.export_plan import ExportPlan
from dpo_workbench.analysis_agent import ANALYSIS_INSTRUCTION, ANALYSIS_SYSTEM


class ScenarioStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.store = ScenarioStore(self.folder)

    def snapshot(self, **overrides):
        return self.store.add_snapshot({"situation": {
            "ScenarioName": "游戏演示", "ScenarioGuid": "game-1",
            "CurrentTime": "2026-01-01T10:20:00Z", "StartTime": "2026-01-01T10:00:00Z",
            "side": {"name": "玩家", "inventory": {"potion": 0}},
        }, **overrides})["snapshot"]

    def scenario_case(self, snapshot=None, template="phase_initial", **overrides):
        snapshot = snapshot or self.snapshot()
        return self.store.create_case({"snapshot_id": snapshot["id"], "template_id": template, **overrides})

    def pair(self, case_id):
        detail = self.store.add_candidate(case_id, {"content": "库存为零，无法购买。", "label": "good"})
        chosen = detail["candidates"][0]["id"]
        detail = self.store.add_candidate(case_id, {"content": "库存充足，可以购买。", "label": "bad"})
        rejected = detail["candidates"][1]["id"]
        self.store.add_pair(case_id, {"chosen_id": chosen, "rejected_id": rejected})

    def test_default_templates_are_seeded_once_and_persist_edits(self):
        templates = self.store.list_templates()
        self.assertEqual([row["name"] for row in templates], ["初始阶段", "中间阶段", "后续阶段", "态势分析 · 初始阶段"])
        self.assertTrue(all(row["system_prompt"] == DEFAULT_SYSTEM for row in templates[:3]))
        self.assertTrue(all(row["instruction"] == DEFAULT_INSTRUCTION for row in templates[:3]))
        self.assertEqual(templates[3]["system_prompt"], ANALYSIS_SYSTEM)
        self.assertEqual(templates[3]["instruction"], ANALYSIS_INSTRUCTION)
        updated = self.store.save_template({"id": "phase_initial", "name": "开始检查"})["template"]
        reopened = ScenarioStore(self.folder)
        self.assertEqual(len(reopened.list_templates()), 4)
        self.assertEqual(reopened.list_templates()[0]["name"], "开始检查")
        self.assertEqual(updated["version"], 2)

    def test_raw_snapshot_uses_simulation_time_and_backend_received_time(self):
        with patch("dpo_workbench.scenario_store.now", return_value="2026-12-04T10:00:00+00:00"):
            result = self.snapshot(received_at="1999-01-01T00:00:00Z")
        self.assertEqual(result["scenario_name"], "游戏演示")
        self.assertEqual(result["scenario_id"], "game-1")
        self.assertEqual(result["scenario_time"], "2026-01-01T10:20:00Z")
        self.assertEqual(result["received_at"], "2026-12-04T10:00:00+00:00")
        self.assertEqual(result["elapsed_seconds"], 1200)
        self.assertEqual(result["time_source"], "situation.CurrentTime")
        fallback = self.snapshot(situation={
            "ScenarioName": "ID 回退字段", "ScenarioID": "scenario-id-fallback",
            "CurrentTime": "2026-01-01T10:20:00Z",
        })
        self.assertEqual(fallback["scenario_id"], "scenario-id-fallback")

    def test_converted_start_time_means_current_time_and_initial_time_means_start(self):
        result = self.snapshot(situation={
            "scenario": {"name": "转换态势", "guid": "converted", "start_time": "2026-01-01T10:20:00Z", "initial_time": "2026-01-01T10:00:00Z"},
            "units": [],
        })
        self.assertEqual(result["scenario_time"], "2026-01-01T10:20:00Z")
        self.assertEqual(result["start_time"], "2026-01-01T10:00:00Z")
        self.assertEqual(result["elapsed_seconds"], 1200)

    def test_missing_simulation_clock_is_never_replaced_with_received_time(self):
        with self.assertRaisesRegex(ValidationError, "想定时间"):
            self.snapshot(situation={"scenario": {"name": "没有时钟"}, "units": []}, received_at="2026-12-04T10:00:00Z")
        self.assertEqual(self.store.list_snapshots(), [])

    def test_missing_clock_can_be_explicitly_supplied_without_mutating_original_situation(self):
        original = {"scenario": {"name": "手动补时"}, "units": []}
        result = self.snapshot(situation=original, scenario_time="第 25 回合")
        self.assertEqual(result["scenario_time"], "第 25 回合")
        self.assertEqual(result["time_source"], "manual")
        self.assertIsNone(result["elapsed_seconds"])
        self.assertEqual(result["situation"], original)

    def test_snapshot_dedup_ignores_key_order_and_received_at(self):
        original = self.snapshot()
        reordered = json.loads(json.dumps(original["situation"], sort_keys=True))
        same = self.snapshot(situation=reordered, received_at="2001-01-01")
        self.assertEqual(same, original)
        self.assertEqual(len(self.store.list_snapshots()), 1)
        different = self.snapshot(scenario_time="2026-01-01T10:21:00Z")
        self.assertNotEqual(different["id"], original["id"])

    def test_capture_metadata_and_snapshot_summaries(self):
        result = self.snapshot(source="middleware", time_source="api.CurrentTime",
                               time_before="2026-01-01T10:19:59Z", time_after="2026-01-01T10:20:01Z")
        self.assertEqual(self.store.get_snapshot(result["id"])["snapshot"], result)
        summary = self.store.list_snapshots()[0]
        self.assertNotIn("situation", summary)
        self.assertEqual(summary["time_before"], "2026-01-01T10:19:59Z")
        self.assertEqual(summary["time_after"], "2026-01-01T10:20:01Z")
        self.assertEqual(summary["source"], "middleware")

    def test_unparseable_or_reset_clock_keeps_elapsed_unknown(self):
        reset = self.snapshot(start_time="2026-01-01T11:00:00Z")
        self.assertIsNone(reset["elapsed_seconds"])
        manual = self.snapshot(scenario_time="第 25 回合", start_time="第 1 回合")
        self.assertIsNone(manual["elapsed_seconds"])

    def test_invalid_and_oversize_snapshot_does_not_persist(self):
        for situation in [{}, [], {"bad": float("nan")}, {"blob": "x" * (MAX_SNAPSHOT_CHARS + 1)}]:
            with self.subTest(kind=type(situation).__name__):
                with self.assertRaises(ValidationError):
                    self.snapshot(situation=situation, scenario_time="2026-01-01T00:00:00Z")
        self.assertEqual(self.store.list_snapshots(), [])

    def test_case_prompt_uses_snapshot_clock_and_freezes_template_fields(self):
        snapshot = self.snapshot()
        detail = self.scenario_case(snapshot)
        context = detail["context"]
        self.assertEqual(context["snapshot_id"], snapshot["id"])
        self.assertEqual(context["template_version"], 1)
        self.assertEqual(context["phase_name"], "初始阶段")
        prompt = detail["case"]["prompt"]
        self.assertIn("想定时间：2026-01-01T10:20:00Z", prompt)
        self.assertIn("阶段：初始阶段", prompt)
        self.assertIn(DEFAULT_INSTRUCTION, prompt)
        self.assertIn("态势解读、方案、依据", prompt)
        self.assertIn("相对关系、分布、资源状态与任务约束", prompt)
        self.assertIn("信息不足时明确指出", prompt)
        self.assertIn('"inventory"', prompt)
        self.assertNotIn(snapshot["received_at"], prompt)
        self.store.save_template({"id": "phase_initial", "name": "新的阶段名", "system_prompt": "新系统指令", "instruction": "新任务要求"})
        old = self.store.get_case(detail["case"]["id"])
        self.assertEqual(old["case"]["prompt"], prompt)
        self.assertEqual(old["case"]["system_prompt"], DEFAULT_SYSTEM)
        self.assertEqual(old["context"]["phase_name"], "初始阶段")
        self.assertEqual(old["context"]["instruction"], DEFAULT_INSTRUCTION)
        newer = self.scenario_case(snapshot)
        self.assertEqual(newer["context"]["template_version"], 2)
        self.assertEqual(newer["context"]["phase_name"], "新的阶段名")
        self.assertEqual(newer["case"]["system_prompt"], "新系统指令")

    def test_sample_specific_overrides_do_not_mutate_template(self):
        detail = self.scenario_case(system_prompt="本样本的角色规则", instruction="仅判断库存。", tags=["回合 1"])
        self.assertEqual(detail["case"]["system_prompt"], "本样本的角色规则")
        self.assertEqual(detail["context"]["instruction"], "仅判断库存。")
        self.assertEqual(detail["case"]["tags"], ["回合 1"])
        template = self.store.list_templates()[0]
        self.assertEqual(template["system_prompt"], DEFAULT_SYSTEM)
        self.assertEqual(template["instruction"], DEFAULT_INSTRUCTION)

    def test_invalid_template_or_oversize_prompt_cannot_leave_orphan_case(self):
        snapshot = self.snapshot()
        with self.assertRaises(NotFound):
            self.scenario_case(snapshot, template="missing-template")
        large = self.snapshot(situation={"CurrentTime": "2026-01-01T10:20:00Z", "blob": "x" * 210000})
        with self.assertRaisesRegex(ValidationError, "200000"):
            self.scenario_case(large)
        self.assertEqual(self.store.stats()["cases"], 0)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM case_context").fetchone()[0], 0)

    def test_list_case_context_and_persistence(self):
        detail = self.scenario_case()
        listed = self.store.list_cases()[0]
        self.assertEqual(listed["context"]["snapshot_id"], detail["context"]["snapshot_id"])
        self.assertEqual(listed["context"]["scenario_time"], detail["context"]["scenario_time"])
        self.assertEqual(listed["context"]["generalization_group"], detail["context"]["generalization_group"])
        self.assertNotIn("situation", listed["context"])
        reopened = ScenarioStore(self.folder)
        self.assertEqual(reopened.get_case(detail["case"]["id"]), detail)

    def test_same_snapshot_all_phases_share_split_but_keep_distinct_prompts(self):
        snapshot = self.snapshot()
        details = [self.scenario_case(snapshot, template=template["id"]) for template in self.store.list_templates()]
        for detail in details:
            self.pair(detail["case"]["id"])
        rows = self.store._paired_rows()
        self.assertEqual(len({row["prompt_hash"] for row in rows}), len(details))
        self.assertEqual({row["split_hash"] for row in rows}, {hashlib.sha256(snapshot["generalization_group"].encode()).hexdigest()})
        audits = self.store.export(format="audit", eval_ratio=.3)
        self.assertEqual(len({row["split"] for row in audits}), 1)
        self.assertEqual({row["context"]["snapshot_id"] for row in audits}, {snapshot["id"]})
        self.assertIn(len(self.store.export(split="train", eval_ratio=.3)), (0, len(details)))
        self.assertIn(len(self.store.export(split="eval", eval_ratio=.3)), (0, len(details)))

    def test_all_times_of_same_scenario_share_one_group_and_split(self):
        first = self.snapshot()
        second = self.snapshot(scenario_time="2026-01-01T11:20:00Z")
        self.assertNotEqual(first["digest"], second["digest"])
        self.assertEqual(first["generalization_group"], "scenario_id:game-1")
        self.assertEqual(first["generalization_group"], second["generalization_group"])
        for snapshot in (first, second):
            for phase in ("phase_initial", "phase_later"):
                self.pair(self.scenario_case(snapshot, template=phase)["case"]["id"])
        for ratio in (0, .1, .3, .5):
            rows = self.store.export(format="audit", eval_ratio=ratio)
            self.assertEqual(len(rows), 4)
            self.assertEqual(len({row["split"] for row in rows}), 1)
            self.assertEqual(len({row["split_hash"] for row in rows}), 1)

    def test_explicit_group_joins_different_scenario_variants(self):
        first = self.snapshot(generalization_group="商店布局变体")
        second = self.snapshot(scenario_name="另一处商店", scenario_id="game-variant-2", generalization_group="商店布局变体")
        self.pair(self.scenario_case(first)["case"]["id"])
        self.pair(self.scenario_case(second)["case"]["id"])
        rows = self.store.export(format="audit", eval_ratio=.3)
        self.assertEqual(len({row["split_hash"] for row in rows}), 1)
        self.assertEqual(len({row["split"] for row in rows}), 1)
        self.assertEqual({row["context"]["generalization_group"] for row in rows}, {"商店布局变体"})

    def test_manual_copy_must_stay_with_all_stages_of_the_source(self):
        snapshot = self.snapshot(generalization_group="groupD")
        original = self.scenario_case(snapshot)["case"]
        self.pair(original["id"])
        self.pair(self.scenario_case(snapshot, template="phase_later")["case"]["id"])
        copy = self.store.import_items([{
            "prompt": "  " + original["prompt"] + "\n", "system_prompt": original["system_prompt"],
            "chosen": "已无现货", "rejected": "库存充足",
        }])["case_ids"][0]
        chosen, rejected = self.store.get_case(copy)["candidates"]
        self.store.add_pair(copy, {"chosen_id": chosen["id"], "rejected_id": rejected["id"]})
        self.pair(self.store.create_case({"prompt": "游戏中的其他问题"})["case"]["id"])
        preview = self.store.export_preview(.1)
        self.assertEqual((preview["groups"], preview["merged_groups"]), (2, 1))
        rows = self.store.export("audit", eval_ratio=.1)
        self.assertEqual({row["split"] for row in rows}, {"train", "eval"})
        self.assertEqual(len({row["effective_split_hash"] for row in rows[:3]}), 1)
        self.assertEqual(len({row["split"] for row in rows[:3]}), 1)
        self.assertEqual(rows[0]["split_hash"], rows[2]["effective_split_hash"])
        self.assertIsNone(rows[2]["context"])

    def test_groups_merge_transitively_and_independently_of_read_order(self):
        def plan(links):
            rows = [{"id": str(i), "case_id": str(i), "prompt_hash": prompt * 64, "split_hash": group * 64,
                     "chosen": f"好 {i}", "rejected": "差"} for i, (prompt, group) in enumerate(links)]
            result = ExportPlan(rows, .1, len(rows))
            self.assertEqual(result.preview["groups"], 2)
            return {row["split_hash"][0]: row["split"] for row in rows}
        links = [("1", "f"), ("2", "e"), ("1", "e"), ("2", "c"), ("3", "d")]
        expected = {"f": "eval", "e": "eval", "c": "eval", "d": "train"}
        self.assertEqual(plan(links), expected)
        self.assertEqual(plan(reversed(links)), expected)

    def test_same_scenario_inherits_existing_explicit_group_for_later_times(self):
        first = self.snapshot(generalization_group="可迁移商店任务")
        later = self.snapshot(scenario_time="2026-01-01T10:21:00Z")
        self.assertEqual(later["generalization_group"], first["generalization_group"])
        with self.assertRaisesRegex(ValidationError, "同一想定"):
            self.snapshot(scenario_time="2026-01-01T10:22:00Z", generalization_group="不同分组")
        self.assertEqual(len(self.store.list_snapshots()), 2)

    def test_same_snapshot_cannot_be_resaved_in_a_different_group(self):
        original = self.snapshot(generalization_group="固定变体组")
        with self.assertRaisesRegex(ValidationError, "相同快照"):
            self.snapshot(generalization_group="另一组")
        self.assertEqual(self.snapshot(), original)
        self.assertEqual(len(self.store.list_snapshots()), 1)

    def test_group_namespace_and_unidentified_snapshot_fallback(self):
        by_id = self.snapshot(scenario_id="同名", scenario_name="地图A")
        by_name = self.snapshot(scenario_id="", scenario_name="同名")
        self.assertEqual(by_id["generalization_group"], "scenario_id:同名")
        self.assertEqual(by_name["generalization_group"], "scenario_name:同名")
        unnamed1 = self.snapshot(situation={"CurrentTime": "第 1 回合", "inventory": {"potion": 0}})
        unnamed2 = self.snapshot(situation={"CurrentTime": "第 2 回合", "inventory": {"potion": 1}})
        self.assertTrue(unnamed1["generalization_group"].startswith("snapshot:"))
        self.assertNotEqual(unnamed1["generalization_group"], unnamed2["generalization_group"])
        summaries = {row["id"]: row for row in self.store.list_snapshots()}
        self.assertEqual(summaries[by_id["id"]]["generalization_group"], by_id["generalization_group"])

    def test_group_validation_does_not_persist_invalid_inputs(self):
        for group in ["x" * 201, None, ["invalid"]]:
            with self.subTest(group_type=type(group).__name__):
                with self.assertRaises(ValidationError):
                    self.snapshot(generalization_group=group)
        self.assertEqual(self.store.list_snapshots(), [])

    def test_legacy_database_migrates_group_and_only_untouched_builtin_templates(self):
        snapshot = self.snapshot()
        legacy_dir = self.folder / "legacy"
        legacy = Store(legacy_dir)
        with legacy.connect() as db:
            db.executescript("""
                CREATE TABLE snapshots (
                    id TEXT PRIMARY KEY,scenario_name TEXT NOT NULL,scenario_id TEXT NOT NULL,
                    scenario_time TEXT NOT NULL,start_time TEXT NOT NULL,elapsed_seconds REAL,
                    received_at TEXT NOT NULL,source TEXT NOT NULL,time_source TEXT NOT NULL,
                    time_before TEXT NOT NULL,time_after TEXT NOT NULL,situation TEXT NOT NULL,digest TEXT NOT NULL UNIQUE
                );
                CREATE TABLE phase_templates (
                    id TEXT PRIMARY KEY,name TEXT NOT NULL,system_prompt TEXT NOT NULL,instruction TEXT NOT NULL,
                    version INTEGER NOT NULL,updated_at TEXT NOT NULL
                );
                CREATE TABLE case_context (
                    case_id TEXT PRIMARY KEY REFERENCES cases(id),snapshot_id TEXT NOT NULL REFERENCES snapshots(id),
                    template_id TEXT NOT NULL REFERENCES phase_templates(id),template_version INTEGER NOT NULL,
                    phase_name TEXT NOT NULL,instruction TEXT NOT NULL,split_hash TEXT NOT NULL
                );
            """)
            db.execute("INSERT INTO snapshots VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                snapshot["id"], snapshot["scenario_name"], snapshot["scenario_id"], snapshot["scenario_time"],
                snapshot["start_time"], snapshot["elapsed_seconds"], snapshot["received_at"], snapshot["source"],
                snapshot["time_source"], snapshot["time_before"], snapshot["time_after"],
                json.dumps(snapshot["situation"]), snapshot["digest"],
            ))
            for identifier, name, version, system in [
                ("phase_initial", "初始阶段", 1, LEGACY_DEFAULT_SYSTEM),
                ("phase_middle", "中间阶段", 2, LEGACY_DEFAULT_SYSTEM),
                ("phase_later", "后续阶段", 1, "人工改写的系统指令"),
            ]:
                db.execute("INSERT INTO phase_templates VALUES (?,?,?,?,?,?)", (
                    identifier, name, system, LEGACY_DEFAULT_INSTRUCTION, version, "2025-01-01T00:00:00Z",
                ))
        frozen = legacy.create_case({"prompt": "历史输入必须保持原样", "system_prompt": LEGACY_DEFAULT_SYSTEM})
        with legacy.connect() as db:
            db.execute("INSERT INTO case_context VALUES (?,?,?,?,?,?,?)", (
                frozen["case"]["id"], snapshot["id"], "phase_initial", 1, "初始阶段",
                LEGACY_DEFAULT_INSTRUCTION, snapshot["digest"],
            ))
        migrated = ScenarioStore(legacy_dir)
        stored_snapshot = migrated.get_snapshot(snapshot["id"])["snapshot"]
        self.assertEqual(stored_snapshot["digest"], snapshot["digest"])
        self.assertEqual(stored_snapshot["generalization_group"], "scenario_id:game-1")
        detail = migrated.get_case(frozen["case"]["id"])
        self.assertEqual(detail["case"], frozen["case"])
        self.assertEqual(detail["context"]["instruction"], LEGACY_DEFAULT_INSTRUCTION)
        self.assertEqual(detail["context"]["template_version"], 1)
        self.assertEqual(detail["context"]["split_hash"], hashlib.sha256(b"scenario_id:game-1").hexdigest())
        templates = {row["id"]: row for row in migrated.list_templates()}
        self.assertEqual(templates["phase_initial"]["version"], 2)
        self.assertEqual(templates["phase_initial"]["system_prompt"], DEFAULT_SYSTEM)
        self.assertEqual(templates["phase_initial"]["instruction"], DEFAULT_INSTRUCTION)
        self.assertEqual(templates["phase_middle"]["system_prompt"], LEGACY_DEFAULT_SYSTEM)
        self.assertEqual(templates["phase_later"]["system_prompt"], "人工改写的系统指令")
        self.assertEqual(ScenarioStore(legacy_dir).get_case(frozen["case"]["id"]), detail)
        self.assertEqual(ScenarioStore(legacy_dir).list_templates(), migrated.list_templates())

    def test_existing_plain_cases_remain_usable_with_no_snapshot_context(self):
        legacy = Store(self.folder).create_case({"prompt": "原有输入"})
        result = self.store.get_case(legacy["case"]["id"])
        self.assertIsNone(result["context"])
        self.pair(legacy["case"]["id"])
        self.assertIsNone(self.store._paired_rows()[0]["context"])
        self.assertEqual(len(self.store.export()), 1)
        created = self.store.create_case({"prompt": "新的普通输入"})
        self.assertIsNone(created["context"])

    def test_middleware_config_defaults_and_persistence(self):
        self.assertEqual(self.store.get_middleware_config(), DEFAULT_MIDDLEWARE)
        updated = self.store.save_middleware_config({"timeout": 12})
        self.assertEqual(updated["timeout"], 12)
        self.assertEqual(updated["ws_url"], DEFAULT_MIDDLEWARE["ws_url"])
        self.assertEqual(ScenarioStore(self.folder).get_middleware_config(), updated)
        with self.assertRaises(ValueError):
            self.store.save_middleware_config({"timeout": -1})
        self.assertEqual(self.store.get_middleware_config(), updated)


if __name__ == "__main__":
    unittest.main()
