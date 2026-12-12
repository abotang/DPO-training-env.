"""Behavioral checks for the standalone DPO collection workbench."""

import json
import io
import hashlib
import zipfile
import http.client
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch
import urllib.error

from dpo_workbench.providers import (ActiveGenerationError, GenerationManager,
                                      ProviderError, generate_response)
from dpo_workbench.store import Store


class WorkbenchStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = Store(self.root)

    def new_case(self, prompt="药水库存为 0，可以购买药水吗？", system="只依据游戏库存回答。"):
        return self.store.create_case({
            "title": "商店 NPC",
            "prompt": prompt,
            "system_prompt": system,
            "tags": ["游戏", "NPC"],
        })["case"]["id"]

    def candidate(self, case_id, content, label="pending"):
        detail = self.store.add_candidate(case_id, {"content": content, "source": "manual"})
        candidate_id = next(row["id"] for row in detail["candidates"] if row["content"] == content)
        if label != "pending":
            self.store.label_candidate(candidate_id, {"label": label, "note": "人工复核"})
        return candidate_id

    def paired_case(self, prompt="药水库存为 0，可以购买药水吗？", system="只依据游戏库存回答。",
                    chosen="药水已经售完了。", rejected="可以，马上给你一瓶药水。"):
        case_id = self.new_case(prompt, system)
        chosen_id = self.candidate(case_id, chosen, "good")
        rejected_id = self.candidate(case_id, rejected, "bad")
        detail = self.store.add_pair(case_id, {
            "chosen_id": chosen_id, "rejected_id": rejected_id, "note": "优选符合库存。",
        })
        return case_id, chosen_id, rejected_id, detail["pairs"][0]["id"]

    def test_labels_alone_do_not_export_training_data(self):
        case_id = self.new_case()
        self.candidate(case_id, "药水售完。", "good")
        self.candidate(case_id, "可以购买药水。", "bad")
        self.assertEqual(self.store.export(), [])
        self.assertEqual(self.store.stats()["pairs"], 0)

    def test_export_preserves_separate_system_and_assistant_messages(self):
        self.paired_case()
        data = self.store.export()
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0], {
            "prompt": [
                {"role": "system", "content": "只依据游戏库存回答。"},
                {"role": "user", "content": "药水库存为 0，可以购买药水吗？"},
            ],
            "chosen": [{"role": "assistant", "content": "药水已经售完了。"}],
            "rejected": [{"role": "assistant", "content": "可以，马上给你一瓶药水。"}],
        })

    def test_empty_system_does_not_add_empty_message(self):
        self.paired_case(system="")
        self.assertEqual(self.store.export()[0]["prompt"], [
            {"role": "user", "content": "药水库存为 0，可以购买药水吗？"},
        ])

    def test_llamafactory_export_keeps_system_and_ranking_fields(self):
        self.paired_case()
        data = self.store.export(format="llamafactory")
        self.assertEqual(data, [{
            "instruction": "药水库存为 0，可以购买药水吗？", "input": "",
            "system": "只依据游戏库存回答。", "chosen": "药水已经售完了。",
            "rejected": "可以，马上给你一瓶药水。",
        }])

    def test_relabel_invalidates_confirmed_pairs(self):
        case_id, chosen_id, _, _ = self.paired_case()
        self.store.label_candidate(chosen_id, {"label": "neutral", "note": "暂时无法判断"})
        self.assertEqual(self.store.get_case(case_id)["pairs"], [])
        self.assertEqual(self.store.export(), [])

    def test_note_update_does_not_invalidate_still_correct_pair(self):
        case_id, chosen_id, _, _ = self.paired_case()
        self.store.label_candidate(chosen_id, {"label": "good", "note": "补充标注理由"})
        self.assertEqual(len(self.store.get_case(case_id)["pairs"]), 1)
        self.assertEqual(len(self.store.export()), 1)

    def test_deleting_pair_keeps_original_answers(self):
        case_id, _, _, pair_id = self.paired_case()
        detail = self.store.delete_pair(pair_id)
        self.assertEqual(detail["case"]["id"], case_id)
        self.assertEqual(len(detail["candidates"]), 2)
        self.assertEqual(detail["pairs"], [])
        self.assertEqual(self.store.export(), [])

    def test_deleting_candidate_removes_only_its_pairs(self):
        case_id, chosen_id, rejected_id, _ = self.paired_case()
        another_bad = self.candidate(case_id, "错误的另一个回答", "bad")
        self.store.add_pair(case_id, {"chosen_id": chosen_id, "rejected_id": another_bad})
        detail = self.store.delete_candidate(rejected_id)
        self.assertEqual({row["id"] for row in detail["candidates"]}, {chosen_id, another_bad})
        self.assertEqual(len(detail["pairs"]), 1)
        self.assertEqual(detail["pairs"][0]["rejected_id"], another_bad)
        self.assertEqual(len(self.store.export()), 1)
        with self.assertRaises(KeyError):
            self.store.delete_candidate(rejected_id)

    def test_deleting_case_removes_answers_pairs_and_reviews(self):
        case_id, _, _, _ = self.paired_case()
        another_case = self.new_case(prompt="其他游戏场景")
        deleted = self.store.delete_case(case_id)
        self.assertEqual(deleted["deleted_case_id"], case_id)
        self.assertEqual((deleted["removed_candidates"], deleted["removed_pairs"]), (2, 1))
        self.assertEqual(self.store.stats(), {"cases": 1, "candidates": 0, "pairs": 0, "pending": 0})
        self.assertEqual(self.store.get_case(another_case)["case"]["id"], another_case)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reviews WHERE case_id=?", (case_id,)).fetchone()[0], 0)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_data_survives_store_reopen(self):
        case_id, _, _, _ = self.paired_case()
        reopened = Store(self.root)
        self.assertEqual(reopened.get_case(case_id), self.store.get_case(case_id))
        self.assertEqual(reopened.export(), self.store.export())

    def test_split_groups_all_pairs_for_same_prompt(self):
        for index in range(24):
            self.paired_case(prompt=f"第 {index} 个游戏关卡的库存状态。")
        self.paired_case(prompt="第 0 个游戏关卡的库存状态。", chosen="药水没货了。")
        self.paired_case(prompt="第 0 个游戏关卡的库存状态。", chosen="目前没有药水可出售。")
        all_rows = self.store.export()
        train = self.store.export(split="train", eval_ratio=0.3)
        evaluation = self.store.export(split="eval", eval_ratio=0.3)
        prompt_set = lambda rows: {json.dumps(row["prompt"], ensure_ascii=False) for row in rows}
        self.assertFalse(prompt_set(train) & prompt_set(evaluation))
        self.assertEqual(len(train) + len(evaluation), len(all_rows))
        self.assertEqual(train, self.store.export(split="train", eval_ratio=0.3))
        self.assertEqual(evaluation, self.store.export(split="eval", eval_ratio=0.3))

    def test_import_labels_require_explicit_pair_confirmation(self):
        result = self.store.import_items([{
            "title": "导入样本", "prompt": "有面包吗？", "tags": ["NPC"],
            "candidates": [
                {"content": "有的。", "label": "good"},
                {"content": "不知道。", "label": "bad"},
            ],
        }])
        self.assertEqual(result["imported"], 1)
        detail = self.store.get_case(result["case_ids"][0])
        self.assertEqual({row["label"] for row in detail["candidates"]}, {"good", "bad"})
        self.assertEqual(self.store.export(), [])

    def test_pair_cannot_mix_answers_from_different_inputs(self):
        first_id = self.new_case("库存为零。")
        second_id = self.new_case("库存有十瓶。")
        chosen_id = self.candidate(first_id, "已售完。", "good")
        rejected_id = self.candidate(second_id, "已售完。", "bad")
        with self.assertRaises(ValueError):
            self.store.add_pair(first_id, {"chosen_id": chosen_id, "rejected_id": rejected_id})
        self.assertEqual(self.store.export(), [])

    def test_pair_requires_explicit_good_and_bad_labels(self):
        case_id = self.new_case()
        first_id = self.candidate(case_id, "已售完。")
        second_id = self.candidate(case_id, "可以购买。", "bad")
        with self.assertRaises(ValueError):
            self.store.add_pair(case_id, {"chosen_id": first_id, "rejected_id": second_id})
        self.assertEqual(self.store.export(), [])

    def test_reversed_or_duplicate_pair_is_rejected(self):
        case_id, chosen_id, rejected_id, _ = self.paired_case()
        for preferred, dispreferred in [(chosen_id, rejected_id), (rejected_id, chosen_id)]:
            with self.subTest(preferred=preferred):
                with self.assertRaises(ValueError):
                    self.store.add_pair(case_id, {"chosen_id": preferred, "rejected_id": dispreferred})
        self.assertEqual(len(self.store.get_case(case_id)["pairs"]), 1)

    def test_blank_or_duplicate_answer_is_rejected(self):
        case_id = self.new_case()
        self.candidate(case_id, "药水售完。")
        for content in ["   ", "药水售完。"]:
            with self.subTest(content=content):
                with self.assertRaises(ValueError):
                    self.store.add_candidate(case_id, {"content": content})
        self.assertEqual(len(self.store.get_case(case_id)["candidates"]), 1)

    def test_malformed_import_rolls_back_the_entire_batch(self):
        before = self.store.stats()
        with self.assertRaises(ValueError):
            self.store.import_items([
                {"title": "有效行", "prompt": "有效输入", "candidates": [{"content": "有效回答"}]},
                {"title": "无效行", "prompt": ""},
            ])
        self.assertEqual(self.store.stats(), before)

    def test_illegal_label_does_not_modify_existing_pair(self):
        case_id, chosen_id, _, _ = self.paired_case()
        with self.assertRaises(ValueError):
            self.store.label_candidate(chosen_id, {"label": "approved"})
        self.assertEqual(len(self.store.get_case(case_id)["pairs"]), 1)
        self.assertEqual(len(self.store.export()), 1)

    def test_same_prompt_cannot_have_duplicate_or_opposite_preference_across_cases(self):
        self.paired_case()
        for chosen, rejected in [
            ("药水已经售完了。", "可以，马上给你一瓶药水。"),
            ("可以，马上给你一瓶药水。", "药水已经售完了。"),
        ]:
            with self.subTest(chosen=chosen):
                with self.assertRaises(ValueError):
                    self.paired_case(chosen=chosen, rejected=rejected)
        self.assertEqual(len(self.store.export()), 1)

    def test_line_endings_and_outer_whitespace_do_not_break_split_grouping(self):
        self.paired_case(prompt="游戏状态\n药水为零", system="库存规则\n只卖现货")
        self.paired_case(prompt="  游戏状态\r\n药水为零  ", system="库存规则\r\n只卖现货\n", chosen="没有药水在售。")
        audit = self.store.export(format="audit", eval_ratio=0.3)
        self.assertEqual(len(audit), 2)
        self.assertEqual(audit[0]["prompt_hash"], audit[1]["prompt_hash"])
        self.assertEqual(audit[0]["split"], audit[1]["split"])

    def test_candidate_text_and_prompt_cannot_be_changed_in_place(self):
        case_id, chosen_id, _, _ = self.paired_case()
        with self.assertRaises(ValueError):
            self.store.update_case(case_id, {"prompt": "被替换的输入"})
        with self.assertRaises(ValueError):
            self.store.label_candidate(chosen_id, {"content": "被替换的回答"})
        self.assertEqual(self.store.get_case(case_id)["case"]["prompt"], "药水库存为 0，可以购买药水吗？")
        self.assertEqual(len(self.store.export()), 1)

    def test_session_secret_is_not_in_public_config_or_database(self):
        secret = "session-secret-for-test"
        public = self.store.save_provider({
            "name": "测试接口", "base_url": "https://unit.invalid/v1", "model": "test-model",
            "api_key_env": "", "api_key": secret,
        })
        self.assertTrue(public["key_configured"])
        self.assertNotIn(secret, json.dumps(public))
        self.assertNotIn("api_key", public)
        self.assertNotIn(secret, json.dumps(self.store.list_providers()))
        with self.store.connect() as db:
            dump = "\n".join(db.iterdump())
        self.assertNotIn(secret, dump)
        reopened = Store(self.root)
        self.assertFalse(reopened.get_provider(public["id"])["key_configured"])

    def test_export_preview_matches_actual_training_partitions(self):
        self.paired_case()
        self.new_case("未配对输入")
        preview = self.store.export_preview(0.25)
        self.assertEqual(preview["pairs"], len(self.store.export()))
        self.assertEqual(preview["train_pairs"], len(self.store.export(split="train", eval_ratio=.25)))
        self.assertEqual(preview["eval_pairs"], len(self.store.export(split="eval", eval_ratio=.25)))
        self.assertEqual(preview["excluded_cases"], 1)

    def test_case_stages_distinguish_missing_answers_pairing_pending_and_ready(self):
        cid = self.new_case()

        def stages():
            return {name for name in ("incomplete", "pairing", "pending", "ready")
                    if self.store.list_cases(status=name)}

        self.assertEqual(stages(), {"incomplete"})
        self.candidate(cid, "第一份", "bad")
        other = self.candidate(cid, "第二份", "bad")
        self.assertEqual(stages(), {"incomplete"})
        self.assertEqual(self.store.list_cases()[0]["bad_count"], 2)
        self.store.label_candidate(other, {"label": "neutral"})
        self.assertEqual(stages(), {"incomplete"})
        selected = self.candidate(cid, "第三份")
        self.assertEqual(stages(), {"pending"})
        self.store.label_candidate(selected, {"label": "good"})
        self.assertEqual(stages(), {"pairing"})
        self.candidate(cid, "新的候选")
        self.assertEqual(stages(), {"pairing", "pending"})
        rejected = self.store.get_case(cid)["candidates"][0]["id"]
        self.store.add_pair(cid, {"chosen_id": selected, "rejected_id": rejected})
        self.assertEqual(stages(), {"ready", "pending"})
        self.assertEqual(self.store.list_cases(status="ready")[0]["good_count"], 1)

    def test_cyclic_preferences_report_related_cases_without_changing_labels(self):
        case_ids = [self.paired_case(chosen=a, rejected=b)[0]
                    for a, b in (("A", "B"), ("B", "C"), ("C", " A\r\n"))]
        separate = self.paired_case(prompt="另一个问题", chosen="A", rejected="C")
        self.assertCountEqual(self.store.export_preview()["cyclic_case_ids"], case_ids)
        self.assertEqual(len(self.store.export()), 4)
        self.store.delete_pair(self.store.get_case(case_ids[-1])["pairs"][0]["id"])
        self.assertEqual(self.store.export_preview()["cyclic_case_ids"], [])
        self.assertEqual(self.store.get_case(separate[0])["pairs"][0]["id"], separate[3])

    def test_bundle_contains_matching_splits_hashes_and_only_training_fields(self):
        for i in range(4):
            self.paired_case(prompt=f"库存 {i}")
        for fmt, ext in (("trl", "jsonl"), ("llamafactory", "json")):
            with self.subTest(fmt=fmt):
                preview = self.store.export_preview(.1)
                self.assertGreater(preview["train_pairs"], 0)
                self.assertGreater(preview["eval_pairs"], 0)
                package = self.store.export_bundle(fmt, .1, revision=preview["revision"])
                with zipfile.ZipFile(io.BytesIO(package)) as archive:
                    manifest = json.loads(archive.read("manifest.json"))
                    self.assertEqual(manifest["revision"], preview["revision"])
                    self.assertNotIn("cyclic_case_ids", manifest)
                    self.assertEqual("dataset_info.json" in archive.namelist(), fmt == "llamafactory")
                    for split in ("train", "eval"):
                        filename = f"dpo_{split}.{ext}"
                        data = archive.read(filename)
                        self.assertNotIn("人工复核", data.decode())
                        self.assertNotIn("优选符合库存", data.decode())
                        self.assertEqual(manifest["files"][filename]["sha256"], hashlib.sha256(data).hexdigest())
                        if fmt == "llamafactory":
                            records = json.loads(data)
                            info = json.loads(archive.read("dataset_info.json"))[f"dpo_{split}"]
                            self.assertTrue(info["ranking"])
                            self.assertEqual(set(info["columns"].values()), set(records[0]))
                            self.assertEqual(info["file_name"], filename)
                        else:
                            records = [json.loads(line) for line in data.splitlines()]
                        self.assertEqual(len(records), preview[split + "_pairs"])
                        self.assertEqual(records, self.store.export(fmt, split, .1))

    def test_single_group_is_train_and_zero_ratio_omits_eval_files(self):
        with self.assertRaises(ValueError):
            self.store.export_bundle()
        self.paired_case()
        self.assertEqual(self.store.export_preview(.5)["train_pairs"], 1)
        self.assertEqual(self.store.export_preview(.5)["eval_pairs"], 0)
        self.paired_case(prompt="另一输入")
        with zipfile.ZipFile(io.BytesIO(self.store.export_bundle("llamafactory", 0))) as archive:
            self.assertNotIn("dpo_eval.json", archive.namelist())
            self.assertEqual(list(json.loads(archive.read("dataset_info.json"))), ["dpo_train"])
        with self.assertRaises(ValueError):
            self.store.export_bundle("audit")

    def test_stale_preview_cannot_be_used_for_other_splits_or_new_pair_set(self):
        _, _, _, old = self.paired_case()
        rev = self.store.export_preview(.1)["revision"]
        self.assertEqual(len(self.store.export(revision=rev)), 1)
        with self.assertRaisesRegex(ValueError, "重新预览"):
            self.store.export_bundle("trl", .3, revision=rev)
        self.store.delete_pair(old)
        self.paired_case(prompt="另一个输入")
        for fn in (self.store.export, self.store.export_bundle):
            with self.assertRaisesRegex(ValueError, "重新预览"):
                fn(revision=rev)

    def test_local_credentials_remain_bound_to_original_provider_url_after_restart(self):
        provider = {
            "id": "local-bound-test", "name": "本机预置", "base_url": "https://original.invalid/v1",
            "model": "test-model", "api_key_env": "",
        }
        self.store.save_provider(provider)
        secret = "bound-local-secret"
        (self.root / "credentials.local.json").write_text(json.dumps({
            provider["id"]: {"api_key": secret, "base_url": provider["base_url"]},
        }), encoding="utf-8")
        configured = Store(self.root)
        self.assertTrue(configured.get_provider(provider["id"])["key_configured"])
        self.assertEqual(configured.get_provider(provider["id"], include_secret=True)["api_key"], secret)
        self.assertNotIn(secret, json.dumps(configured.list_providers()))
        configured.save_provider({**provider, "base_url": "https://different.invalid/v1"})
        self.assertFalse(configured.get_provider(provider["id"])["key_configured"])
        restarted = Store(self.root)
        self.assertFalse(restarted.get_provider(provider["id"])["key_configured"])
        self.assertEqual(restarted.get_provider(provider["id"], include_secret=True)["api_key"], "")

    def test_thinking_mode_persists_and_omitted_edit_preserves_choice(self):
        provider = {"id": "thinking-choice", "name": "思考模式", "base_url": "https://unit.invalid/v1",
                    "model": "test-model", "api_key_env": ""}
        for choice in (False, True, None):
            with self.subTest(choice=choice):
                public = self.store.save_provider({**provider, "enable_thinking": choice})
                self.assertIs(public["enable_thinking"], choice)
                self.assertIs(Store(self.root).get_provider(provider["id"])["enable_thinking"], choice)
                edited = self.store.save_provider({**provider, "name": "改名后"})
                self.assertIs(edited["enable_thinking"], choice)
        for invalid in (0, 1, "false", "true", [], {}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.store.save_provider({**provider, "enable_thinking": invalid})

    def test_old_provider_database_migrates_aliyun_flash_without_changing_other_defaults(self):
        legacy_dir = self.root / "legacy"
        legacy_dir.mkdir()
        with sqlite3.connect(legacy_dir / "workbench.sqlite3") as db:
            db.execute("""CREATE TABLE providers (id TEXT PRIMARY KEY, name TEXT NOT NULL, base_url TEXT NOT NULL,
                model TEXT NOT NULL, api_key_env TEXT NOT NULL, temperature REAL NOT NULL,
                max_tokens INTEGER NOT NULL, timeout REAL NOT NULL)""")
            db.executemany("INSERT INTO providers VALUES (?,?,?,?,?,?,?,?)", [
                ("aliyun", "阿里云", "https://example.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
                 "deepseek-v4.1-flash", "DPO_API_KEY", .7, 4096, 120),
                ("other", "其他接口", "https://unit.invalid/v1", "test-model", "DPO_API_KEY", .7, 4096, 120),
            ])
        db.close()
        migrated = Store(legacy_dir)
        self.assertIs(migrated.get_provider("aliyun")["enable_thinking"], False)
        self.assertIsNone(migrated.get_provider("other")["enable_thinking"])
        configured = migrated.get_provider("aliyun")
        migrated.save_provider({**configured, "enable_thinking": None})
        self.assertIsNone(Store(legacy_dir).get_provider("aliyun")["enable_thinking"])

    def test_new_aliyun_flash_provider_defaults_thinking_off(self):
        provider = self.store.save_provider({
            "name": "阿里云 Flash", "base_url": "https://example.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
            "model": "deepseek-v4.1-flash", "api_key_env": "",
        })
        self.assertIs(provider["enable_thinking"], False)


class WorkbenchProviderTests(unittest.TestCase):
    def provider(self):
        return {
            "id": "provider-test", "name": "模拟云端", "base_url": "https://unit.invalid/v1",
            "model": "test-model", "api_key": "test-secret-never-export",
            "temperature": 0.8, "max_tokens": 128, "timeout": 10,
        }

    def fake_opener(self, payload):
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        opener = MagicMock()
        opener.open.return_value = response
        return opener

    def test_cloud_request_and_metadata_keep_secret_out_of_result(self):
        opener = self.fake_opener({
            "choices": [{"message": {"content": "药水售完了。"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 15, "completion_tokens": 4, "total_tokens": 19},
            "unexpected_sensitive_field": "test-secret-never-export",
        })
        with patch("dpo_workbench.providers.urllib.request.build_opener", return_value=opener):
            result = generate_response(self.provider(), "药水库存为 0。", "你是 NPC。")
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://unit.invalid/v1/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-secret-never-export")
        body = json.loads(request.data.decode("utf-8"))
        self.assertEqual(body["messages"], [
            {"role": "system", "content": "你是 NPC。"},
            {"role": "user", "content": "药水库存为 0。"},
        ])
        self.assertEqual(result["content"], "药水售完了。")
        self.assertEqual(result["metadata"]["usage"]["total_tokens"], 19)
        self.assertNotIn("test-secret-never-export", json.dumps(result))

    def test_structured_role_request_requires_json_object(self):
        opener = self.fake_opener({
            "choices": [{"message": {"content": '{"version":1,"core_airspace":null}'},
                         "finish_reason": "stop"}],
        })
        with patch("dpo_workbench.providers.urllib.request.build_opener", return_value=opener):
            result = generate_response(self.provider(), '{"situation":{}}', "联合指挥 JSON", json_output=True)
        body = json.loads(opener.open.call_args.args[0].data.decode("utf-8"))
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertTrue(result["metadata"]["json_output"])
        invalid = self.fake_opener({
            "choices": [{"message": {"content": "不是 JSON"}, "finish_reason": "stop"}],
        })
        with patch("dpo_workbench.providers.urllib.request.build_opener", return_value=invalid):
            with self.assertRaisesRegex(ProviderError, "JSON"):
                generate_response(self.provider(), '{}', "联合指挥 JSON", json_output=True)

    def test_thinking_mode_is_sent_only_for_an_explicit_boolean(self):
        for choice in (False, True, None):
            with self.subTest(choice=choice):
                opener = self.fake_opener({"choices": [{"message": {"content": "最终回答"}, "finish_reason": "stop"}]})
                with patch("dpo_workbench.providers.urllib.request.build_opener", return_value=opener):
                    result = generate_response({**self.provider(), "enable_thinking": choice}, "测试输入")
                body = json.loads(opener.open.call_args.args[0].data)
                if choice is None:
                    self.assertNotIn("enable_thinking", body)
                else:
                    self.assertIs(body["enable_thinking"], choice)
                self.assertIs(result["metadata"]["enable_thinking"], choice)

    def test_aliyun_flash_uses_disabled_thinking_default_and_allows_override(self):
        aliyun = {**self.provider(), "base_url": "https://example.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
                  "model": "deepseek-v4.1-flash"}
        for config, expected in ((aliyun, False), ({**aliyun, "enable_thinking": True}, True),
                                 ({**aliyun, "enable_thinking": None}, None), (self.provider(), None)):
            with self.subTest(expected=expected, url=config["base_url"]):
                opener = self.fake_opener({"choices": [{"message": {"content": "最终回答"}, "finish_reason": "stop"}]})
                with patch("dpo_workbench.providers.urllib.request.build_opener", return_value=opener):
                    generate_response(config, "测试输入")
                body = json.loads(opener.open.call_args.args[0].data)
                if expected is None:
                    self.assertNotIn("enable_thinking", body)
                else:
                    self.assertIs(body["enable_thinking"], expected)

    def test_invalid_thinking_mode_does_not_send_a_request(self):
        for value in (0, 1, "false", "true", []):
            with self.subTest(value=value), patch("dpo_workbench.providers.urllib.request.build_opener") as opener:
                with self.assertRaisesRegex(ProviderError, "思考模式"):
                    generate_response({**self.provider(), "enable_thinking": value}, "测试输入")
                opener.assert_not_called()

    def test_reasoning_only_response_is_not_saved_as_a_final_answer(self):
        opener = self.fake_opener({"choices": [{"message": {
            "content": "", "reasoning_content": "PRIVATE_REASONING_TEXT",
        }, "finish_reason": "length"}]})
        with patch("dpo_workbench.providers.urllib.request.build_opener", return_value=opener):
            with self.assertRaisesRegex(ProviderError, "仅返回思考内容") as raised:
                generate_response(self.provider(), "测试输入")
        self.assertNotIn("PRIVATE_REASONING_TEXT", str(raised.exception))

    def test_provider_error_does_not_echo_response_body_or_credentials(self):
        opener = MagicMock()
        opener.open.side_effect = urllib.error.HTTPError(
            "https://unit.invalid/v1/chat/completions", 401,
            "test-secret-never-export", {}, io.BytesIO(b"test-secret-never-export"),
        )
        with patch("dpo_workbench.providers.urllib.request.build_opener", return_value=opener):
            with self.assertRaises(ProviderError) as raised:
                generate_response(self.provider(), "测试输入")
        self.assertIn("401", str(raised.exception))
        self.assertNotIn("test-secret-never-export", str(raised.exception))

    def test_empty_or_truncated_responses_are_rejected(self):
        for content, finish_reason in [("", "stop"), ("部分文本", "length"), (None, "stop")]:
            with self.subTest(content=content, finish_reason=finish_reason):
                opener = self.fake_opener({"choices": [{
                    "message": {"content": content}, "finish_reason": finish_reason,
                }]})
                with patch("dpo_workbench.providers.urllib.request.build_opener", return_value=opener):
                    with self.assertRaises(ProviderError):
                        generate_response(self.provider(), "测试输入")

    def test_remote_http_is_rejected_before_any_network_call(self):
        provider = self.provider()
        provider["base_url"] = "http://unit.invalid/v1"
        with patch("dpo_workbench.providers.urllib.request.build_opener") as build:
            with self.assertRaises(ProviderError):
                generate_response(provider, "测试输入")
            build.assert_not_called()

    def test_generation_job_keeps_success_before_a_later_failure(self):
        store = MagicMock()
        store.get_case.return_value = {"case": {"prompt": "游戏输入", "system_prompt": "系统提示"}}
        store.get_provider.return_value = self.provider()
        manager = GenerationManager(store)
        self.addCleanup(manager.close)
        with patch("dpo_workbench.providers.generate_response", side_effect=[
            {"content": "完整回答", "model": "test-model", "metadata": {}},
            ProviderError("模型接口限流，请稍后重试。"),
        ]):
            job_id = manager.start("case-test", "provider-test", 2)["job_id"]
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                job = manager.get(job_id)
                if job["status"] in ("completed", "failed"):
                    break
                time.sleep(0.01)
            self.assertEqual(job["status"], "failed")
            self.assertEqual(job["completed"], 1)
            self.assertEqual(job["attempted"], 2)
        store.add_candidate.assert_called_once()
        self.assertEqual(store.add_candidate.call_args.args[1]["content"], "完整回答")
        self.assertEqual(store.add_candidate.call_args.args[1]["source"], "cloud")
        self.assertIn("限流", job["error"])

    def test_deletion_waits_for_active_generation(self):
        with tempfile.TemporaryDirectory() as root:
            store = Store(root)
            case_id = store.create_case({"prompt": "游戏态势"})["case"]["id"]
            candidate_id = store.add_candidate(case_id, {"content": "旧方案"})["candidates"][0]["id"]
            provider_id = store.save_provider({"name": "测试", "base_url": "http://127.0.0.1:1/v1",
                                               "model": "mock", "api_key_env": ""})["id"]
            manager = GenerationManager(store)
            self.addCleanup(manager.close)
            entered, release = threading.Event(), threading.Event()

            def slow_response(*_args, **_kwargs):
                entered.set()
                release.wait(3)
                return {"content": "新方案", "model": "mock", "metadata": {}}

            with patch("dpo_workbench.providers.generate_response", side_effect=slow_response):
                job_id = manager.start(case_id, provider_id, 1)["job_id"]
                self.assertTrue(entered.wait(3))
                with self.assertRaises(ActiveGenerationError):
                    manager.delete_candidate(candidate_id)
                with self.assertRaises(ActiveGenerationError):
                    manager.delete_case(case_id)
                release.set()
                for _ in range(300):
                    if manager.get(job_id)["status"] not in ("queued", "running"):
                        break
                    time.sleep(.01)
            self.assertEqual(manager.get(job_id)["status"], "completed")
            self.assertEqual(manager.delete_case(case_id)["removed_candidates"], 2)


class WorkbenchHTTPTests(unittest.TestCase):
    def setUp(self):
        from dpo_workbench.server import create_server

        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.server = create_server(Path(self.temp.name), port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.port = self.server.server_address[1]
        status, _, data = self.request("GET", "/api/bootstrap")
        self.assertEqual(status, 200)
        self.token = json.loads(data)["csrf_token"]

    def stop_server(self):
        self.server.manager.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def request(self, method, path, body=None, token=False, headers=None):
        request_headers = dict(headers or {})
        if token:
            request_headers["X-DPO-Token"] = self.token
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            request_headers.setdefault("Content-Type", "application/json")
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            connection.request(method, path, body=body, headers=request_headers)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def test_write_requires_csrf_token(self):
        status, _, _ = self.request("POST", "/api/cases", {"prompt": "游戏输入"})
        self.assertEqual(status, 403)
        self.assertEqual(self.server.store.stats()["cases"], 0)

    def test_external_origin_and_host_are_rejected(self):
        status, _, _ = self.request("POST", "/api/cases", {"prompt": "游戏输入"}, token=True,
                                    headers={"Origin": "https://untrusted.example"})
        self.assertEqual(status, 403)
        status, _, _ = self.request("GET", "/api/bootstrap", headers={"Host": "untrusted.example"})
        self.assertEqual(status, 403)
        self.assertEqual(self.server.store.stats()["cases"], 0)

    def test_invalid_json_does_not_write_partial_data(self):
        status, _, data = self.request("POST", "/api/cases", body=b'{"prompt":', token=True,
                                      headers={"Content-Type": "application/json"})
        self.assertEqual(status, 400)
        self.assertIn("error", json.loads(data))
        self.assertEqual(self.server.store.stats()["cases"], 0)

    def test_manual_collection_and_export_round_trip(self):
        status, _, data = self.request("POST", "/api/cases", {
            "title": "API 流程", "prompt": "初始库存为零", "system_prompt": "根据库存回答",
        }, token=True)
        self.assertIn(status, (200, 201))
        case_id = json.loads(data)["case"]["id"]
        ids = []
        for content, label in [("药水售完", "good"), ("可以购买药水", "bad")]:
            status, _, data = self.request("POST", f"/api/cases/{case_id}/candidates", {
                "content": content, "label": label,
            }, token=True)
            self.assertIn(status, (200, 201))
            ids.append(next(c["id"] for c in json.loads(data)["candidates"] if c["content"] == content))
        status, _, _ = self.request("POST", f"/api/cases/{case_id}/pairs", {
            "chosen_id": ids[0], "rejected_id": ids[1], "note": "库存一致性",
        }, token=True)
        self.assertIn(status, (200, 201))
        status, headers, data = self.request("GET", "/api/export?format=trl&split=all&eval_ratio=0.1")
        self.assertEqual(status, 200)
        self.assertIn("attachment", headers.get("Content-Disposition", ""))
        rows = [json.loads(line) for line in data.decode("utf-8").splitlines() if line]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["chosen"], [{"role": "assistant", "content": "药水售完"}])
        self.assertEqual(rows[0]["rejected"], [{"role": "assistant", "content": "可以购买药水"}])

    def test_preference_import_review_and_bundle_http(self):
        items = [{"prompt": f"库存为 {count} 件", "chosen": f"有 {count} 件", "rejected": "售完"}
                 for count in (1, 2, 3)]
        status, _, data = self.request("POST", "/api/import", {"items": items}, token=True)
        self.assertEqual(status, 201)
        cases = json.loads(data)["case_ids"]
        self.assertEqual(len(cases), len(items))
        status, _, data = self.request("GET", "/api/cases?status=pairing")
        self.assertEqual(len(json.loads(data)["cases"]), 3)
        self.assertEqual(self.request("GET", "/api/export?split=bundle")[0], 400)
        for cid in cases:
            _, _, data = self.request("GET", "/api/cases/" + cid)
            good, bad = json.loads(data)["candidates"]
            status, _, _ = self.request("POST", f"/api/cases/{cid}/pairs", {
                "chosen_id": good["id"], "rejected_id": bad["id"],
            }, token=True)
            self.assertIn(status, (200, 201))
        preview = json.loads(self.request("GET", "/api/export/preview")[2])
        path = "/api/export?format=trl&split=bundle&revision=" + preview["revision"]
        status, headers, body = self.request("GET", path)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "application/zip")
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            self.assertEqual(set(archive.namelist()), {"manifest.json", "dpo_train.jsonl", "dpo_eval.jsonl"})
            self.assertEqual(json.loads(archive.read("manifest.json"))["pairs"], 3)
        self.assertEqual(self.request("GET", path + "&eval_ratio=0")[0], 400)

    def test_stale_tab_does_not_remove_new_pairs_or_overwrite_a_saved_note(self):
        store = self.server.store
        case_id = store.import_items([{"prompt": "库存", "chosen": "有", "rejected": "售完"}])["case_ids"][0]
        good, bad = store.get_case(case_id)["candidates"]
        old = {"label": "good", "note": "", "pair_ids": []}
        endpoint = "/api/candidates/" + good["id"]
        pair = store.add_pair(case_id, {"chosen_id": good["id"], "rejected_id": bad["id"]})["pairs"][0]
        status, _, _ = self.request("PATCH", endpoint, {"label": "bad", "expected": old}, token=True)
        self.assertEqual(status, 409)
        self.assertEqual(store.get_case(case_id)["pairs"], [pair])
        self.assertEqual(self.request("PATCH", endpoint, {"note": "已核对", "expected": old}, token=True)[0], 200)
        self.assertEqual(self.request("PATCH", endpoint, {"note": "旧窗口", "expected": old}, token=True)[0], 409)
        self.assertEqual(store.get_case(case_id)["candidates"][0]["note"], "已核对")
        current = {**old, "note": "已核对", "pair_ids": [pair["id"]]}
        status, _, _ = self.request("PATCH", endpoint, {"label": "bad", "expected": current}, token=True)
        self.assertEqual(status, 200)
        self.assertEqual(store.get_case(case_id)["pairs"], [])

    def test_delete_routes_require_token_and_return_updated_data(self):
        case_id = self.server.store.create_case({"prompt": "游戏输入"})["case"]["id"]
        candidate_id = self.server.store.add_candidate(case_id, {"content": "一个回答"})["candidates"][0]["id"]
        status, _, _ = self.request("DELETE", f"/api/candidates/{candidate_id}")
        self.assertEqual(status, 403)
        status, _, body = self.request("DELETE", f"/api/candidates/{candidate_id}", token=True)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["candidates"], [])
        status, _, body = self.request("DELETE", f"/api/cases/{case_id}", token=True)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["deleted_case_id"], case_id)
        status, _, _ = self.request("GET", f"/api/cases/{case_id}")
        self.assertEqual(status, 404)

    def test_provider_response_identifies_new_item_with_duplicate_name_and_model(self):
        provider = {"name": "同名教师模型", "model": "same-model", "api_key_env": ""}
        status, _, first_data = self.request("POST", "/api/providers", {
            **provider, "base_url": "https://first.invalid/v1",
        }, token=True)
        self.assertEqual(status, 200)
        first = json.loads(first_data)["provider"]
        status, _, second_data = self.request("POST", "/api/providers", {
            **provider, "base_url": "https://second.invalid/v1",
        }, token=True)
        self.assertEqual(status, 200)
        response = json.loads(second_data)
        second = response["provider"]
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(second["base_url"], "https://second.invalid/v1")
        self.assertEqual(second, next(item for item in response["providers"] if item["id"] == second["id"]))
        self.assertEqual(len(response["providers"]), 2)
        self.assertEqual(self.server.store.get_provider(first["id"])["base_url"], "https://first.invalid/v1")


if __name__ == "__main__":
    unittest.main()
