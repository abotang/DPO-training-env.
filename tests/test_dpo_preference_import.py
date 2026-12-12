"""Single-turn preference import, review and round-trip checks with synthetic data."""
import copy
import tempfile
import unittest

from dpo_workbench.preference_import import normalize_import_item
from dpo_workbench.store import Store, ValidationError


TEXT = {"prompt": " 还有库存吗？\r\n", "chosen": " 有。\n", "rejected": " 无。 "}
CHAT = {
    "prompt": [{"role": "system", "content": " 简短回答。 "},
               {"role": "user", "content": TEXT["prompt"]}],
    "chosen": [{"role": "assistant", "content": TEXT["chosen"]}],
    "rejected": [{"role": "assistant", "content": TEXT["rejected"]}],
}
ALPACA = {
    "instruction": TEXT["prompt"], "input": "", "system": " 简短回答。 ",
    "chosen": TEXT["chosen"], "rejected": TEXT["rejected"],
}


class PreferenceNormalizationTests(unittest.TestCase):
    def test_native_items_are_unchanged(self):
        native = {"prompt": "Q", "candidates": [{"content": "A", "note": "复核"}]}
        self.assertEqual(normalize_import_item(native), native)
        self.assertEqual(normalize_import_item({"prompt": "Q"}), {"prompt": "Q"})

    def test_text_preserves_source_labels_and_whitespace_without_mutating_input(self):
        row = dict(TEXT, source="人工整理", title="库存", tags=["商店"], system_prompt="店员")
        original = copy.deepcopy(row)
        normalized = normalize_import_item(row)
        self.assertEqual(row, original)
        for key in ("prompt", "title", "tags", "system_prompt"):
            self.assertEqual(normalized[key], row[key])
        for candidate, key, label in zip(normalized["candidates"], ("chosen", "rejected"), ("good", "bad")):
            self.assertEqual(candidate["source"], row["source"])
            self.assertEqual(candidate["label"], label)
            self.assertEqual(candidate["content"], row[key])
            self.assertEqual(candidate["metadata"], {"import_format": "trl", "preference": key})

    def test_instruction_and_input_use_one_separator_only_when_both_present(self):
        for instruction, extra, expected in (
            (" 任务\n", " 数据\n", " 任务\n\n 数据\n"), ("", " 数据 ", " 数据 "), ("任务", "", "任务")
        ):
            with self.subTest(expected=expected):
                result = normalize_import_item(dict(ALPACA, instruction=instruction, input=extra, history=[]))
                self.assertEqual(result["prompt"], expected)
                self.assertEqual(result["system_prompt"], ALPACA["system"])
                self.assertEqual(result["candidates"][0]["metadata"]["instruction_length"], len(instruction))

    def test_ambiguous_or_lossy_rows_fail_explicitly(self):
        for row in (
            None, {"prompt": "Q", "chosen": "A"}, {"prompt": "Q", "rejected": "B"},
            {"chosen": "A", "rejected": "B"}, dict(TEXT, instruction="Q"),
            dict(TEXT, prompt=" "), dict(TEXT, chosen=""), dict(TEXT, rejected=None),
            dict(TEXT, candidates=[]), dict(TEXT, review_history=[]),
            dict(TEXT, input="额外输入"), dict(TEXT, system="s", system_prompt="s2"),
            dict(ALPACA, history=[["q", "a"]]), dict(ALPACA, input={"text": "Q"}),
            dict(ALPACA, instruction="", input=""), dict(ALPACA, system=42),
            dict(CHAT, system="第二条系统消息"), dict(CHAT, prompt=[]),
            dict(CHAT, prompt=CHAT["prompt"] * 2), dict(CHAT, prompt=CHAT["chosen"]),
            dict(CHAT, chosen="A"), dict(CHAT, rejected=[]), dict(TEXT, chosen=CHAT["chosen"]),
            dict(CHAT, rejected=CHAT["prompt"]), dict(CHAT, chosen=CHAT["chosen"] * 2),
            dict(CHAT, chosen=[{"role": "assistant", "content": "A", "tool_calls": []}]),
            dict(CHAT, rejected=[{"role": "assistant", "content": [{"text": "A"}]}]),
        ):
            with self.subTest(row=row), self.assertRaises(ValueError):
                normalize_import_item(row)


class PreferenceImportTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.store = Store(root.name)

    def assert_round_trip(self, row, format_name):
        case_id = self.store.import_items([row])["case_ids"][0]
        detail = self.store.get_case(case_id)
        self.assertEqual(detail["pairs"], [])
        self.assertEqual(self.store.export(), [])
        chosen, rejected = detail["candidates"]
        self.assertEqual([chosen["label"], rejected["label"]], ["good", "bad"])
        self.assertEqual(chosen["source"], "import:" + format_name)
        self.store.add_pair(case_id, {"chosen_id": chosen["id"], "rejected_id": rejected["id"]})
        self.assertEqual(self.store.export(format=format_name), [row])
        with self.assertRaisesRegex(ValidationError, "审计"):
            self.store.import_items(self.store.export(format="audit"))

    def test_chat_round_trip_requires_confirmation(self):
        self.assert_round_trip(CHAT, "trl")

    def test_chat_without_system_round_trip(self):
        self.assert_round_trip(dict(CHAT, prompt=CHAT["prompt"][1:]), "trl")

    def test_llamafactory_round_trip_requires_confirmation(self):
        self.assert_round_trip(ALPACA, "llamafactory")

    def test_text_and_native_rows_can_share_a_batch(self):
        result = self.store.import_items([
            {"prompt": "原生样本", "candidates": [{"content": "候选"}]},
            dict(TEXT, source="历史评审"),
        ])
        native, imported = [self.store.get_case(case_id) for case_id in result["case_ids"]]
        self.assertEqual(native["candidates"][0]["label"], "pending")
        self.assertEqual(imported["case"]["prompt"], TEXT["prompt"])
        self.assertEqual([c["source"] for c in imported["candidates"]], ["历史评审"] * 2)
        self.assertEqual([c["content"] for c in imported["candidates"]], [TEXT["chosen"], TEXT["rejected"]])
        self.assertEqual(self.store.export(), [])

    def test_invalid_row_rolls_back_whole_mixed_batch_and_identifies_index(self):
        for invalid in (dict(TEXT, candidates=[]), dict(TEXT, rejected=TEXT["chosen"].strip())):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(ValidationError, "第 3 条"):
                    self.store.import_items([{"prompt": "原生样本"}, TEXT, invalid])
                self.assertEqual(self.store.stats()["cases"], 0)
                self.assertEqual(self.store.stats()["candidates"], 0)


if __name__ == "__main__":
    unittest.main()
