"""Source-only tests for the desktop view helpers and real workbench archive."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dpo_workbench.store import Store
from local_training.overlay.dpo_bundle import apply_bundle_args, import_bundle, inspect_bundle
from local_training.overlay.studio_widgets import action_feedback, batches, bundle_summary, facts, open_batch, pair_preview


class StudioTests(unittest.TestCase):
    def test_comparison_keeps_long_answers_and_escapes_labels(self):
        text = "段落\n" * 2000
        output = pair_preview([{"instruction": "任务 <img>", "chosen": text, "rejected": "<script>"}], 2)
        self.assertIn("偏好对 3", output)
        self.assertIn("&lt;img&gt;", output)
        self.assertIn("&lt;script&gt;", output)
        self.assertIn(text, output)
        self.assertNotIn("<script>", output)
        self.assertIsNone(pair_preview([{"messages": []}], 0))

    def test_render_parameters_and_obscure_sensitive_command_options(self):
        html = facts("<!--km-facts-->", "DPO", 2, 13, 4096, "CPU")
        for value in ("DPO", "26", "4,096", "CPU"):
            self.assertIn(value, html)
        self.assertEqual(action_feedback(None), "")
        text = action_feedback("llamafactory-cli train\n --swanlab_api_key test-secret\n --dataset dpo_train")
        self.assertNotIn("test-secret", text)
        self.assertIn("dpo_train", text)
        self.assertIn("&lt;svg&gt;", action_feedback("<svg>"))

    def test_export_and_reopen_the_same_validated_batch(self):
        with TemporaryDirectory() as tmp, patch.dict("os.environ", {"KM_BUNDLE_ROOT": tmp}):
            root = Path(tmp)
            store = Store(root / "workbench")
            for num in range(3):
                cid = store.import_items([{"prompt": f"库存 {num}", "chosen": "确认", "rejected": "未知"}])["case_ids"][0]
                a, b = store.get_case(cid)["candidates"]
                store.add_pair(cid, {"chosen_id": a["id"], "rejected_id": b["id"]})
            path = root / "batch.zip"
            path.write_bytes(store.export_bundle("llamafactory"))
            folder = import_bundle(path, root)
            self.assertEqual(batches(), [folder.name])
            self.assertEqual(open_batch(folder.name), folder)
            self.assertIn("逐轮评估", bundle_summary(inspect_bundle(folder)))
            args = {"stage": "dpo", "dataset": "dpo_train", "dataset_dir": str(folder), "val_size": .1}
            apply_bundle_args(args)
            self.assertEqual((args["val_size"], args["eval_dataset"]), (0, "dpo_eval"))
            with self.assertRaises(ValueError):
                open_batch("../" + folder.name)
            with self.assertRaises(ValueError):
                apply_bundle_args(dict(args, dataset="dpo_train,dpo_eval"))
            (folder / "dpo_eval.json").write_bytes(b"[]")
            with self.assertRaises(ValueError):
                open_batch(folder.name)
