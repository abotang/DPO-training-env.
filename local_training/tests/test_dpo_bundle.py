"""Stand-alone archive checks using only temporary, synthetic text preferences."""
import hashlib
import json
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
import warnings
import zipfile

from local_training.overlay import dpo_bundle as bundle


def encode(obj):
    return json.dumps(obj, ensure_ascii=False).encode()


def example(has_eval=True):
    train = dict(instruction="书架上有 2 本书，借出 1 本，还剩多少？", input="", system="图书馆助手",
                 chosen="还剩 1 本。", rejected="还剩 3 本。")
    rows = {"dpo_train": [train]}
    if has_eval:
        rows["dpo_eval"] = [dict(train, instruction="书架上还有几本？", chosen="请提供原始库存。")]
    registry = {}
    files = {}
    info = dict(format="llamafactory", revision="a" * 64, files={}, pairs=len(rows), groups=len(rows),
                train_pairs=1, train_groups=1, eval_pairs=int(has_eval), eval_groups=int(has_eval))
    for split, records in rows.items():
        name = split + ".json"
        files[name] = encode(records)
        registry[split] = {"file_name": name, "ranking": True, "columns": {
            "prompt": "instruction", "query": "input", "system": "system", "chosen": "chosen", "rejected": "rejected",
        }}
        info["files"][name] = dict(rows=1, sha256=hashlib.sha256(files[name]).hexdigest())
    files["manifest.json"] = encode(info)
    files["dataset_info.json"] = encode(registry)
    return files


class TestBundle(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "已导入"
        self.path = Path(folder.name) / "训练包.zip"

    def archive(self, files, *, extra=None):
        with zipfile.ZipFile(self.path, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, data in files.items():
                zf.writestr(name, data)
            if extra:
                zf.writestr(extra, "test")
        return self.path

    def reject(self, files, *, extra=None):
        with self.assertRaisesRegex(ValueError, "[一-龥]"):
            bundle.import_bundle(self.archive(files, extra=extra), self.root)
        self.assertFalse(self.root.exists() and list(self.root.iterdir()))

    def test_import_and_pin_splits(self):
        files = example()
        path = bundle.import_bundle(self.archive(files), self.root)
        self.assertEqual(path.parent, self.root)
        self.assertEqual({file.name: file.read_bytes() for file in path.iterdir()}, files)
        self.assertEqual(bundle.inspect_bundle(path), json.loads(files["manifest.json"]))
        self.assertEqual(bundle.import_bundle(self.path, self.root), path)
        self.assertEqual(list(self.root.iterdir()), [path])
        args = dict(dataset_dir=str(path), stage="dpo", dataset="dpo_train",
                    val_size=.2, eval_strategy="steps", eval_steps=100, per_device_train_batch_size=2)
        self.assertIs(bundle.apply_bundle_args(args), args)
        self.assertEqual(args["val_size"], 0)
        self.assertEqual(args["eval_strategy"], "epoch")
        self.assertEqual(args["eval_dataset"], "dpo_eval")
        self.assertTrue(args["do_eval"])
        self.assertEqual(args["per_device_eval_batch_size"], 2)
        self.assertNotIn("eval_steps", args)
        for bad in ("dpo_eval", "dpo_train,dpo_eval", ["dpo_train", "dpo_eval"]):
            with self.assertRaisesRegex(ValueError, "dpo_eval"):
                bundle.apply_bundle_args(dict(args, dataset=bad))
        with self.assertRaisesRegex(ValueError, "验证集"):
            bundle.apply_bundle_args(dict(args, eval_dataset="dpo_train"))

    def test_training_only_bundle_never_fakes_a_holdout(self):
        path = bundle.import_bundle(self.archive(example(False)), self.root)
        args = dict(dataset_dir=path, stage="dpo", dataset=["dpo_train"], val_size=.5, do_eval=True)
        bundle.apply_bundle_args(args)
        self.assertEqual(args["dataset"], "dpo_train")
        self.assertEqual(args["val_size"], 0)
        self.assertFalse(args["do_eval"])
        self.assertEqual(args["eval_strategy"], "no")
        self.assertNotIn("eval_dataset", args)
        with self.assertRaisesRegex(ValueError, "验证集"):
            bundle.apply_bundle_args(dict(args, eval_dataset="dpo_eval"))

    def test_other_directories_are_unchanged(self):
        self.root.mkdir()
        another = self.root / "km-dpo-example"
        another.mkdir()
        self.assertIsNone(bundle.inspect_bundle(another))
        for manifest in (b"{}", b"not-json", b'{"format":"other"}'):
            (self.root / "manifest.json").write_bytes(manifest)
            args = dict(dataset_dir=self.root, dataset="custom", stage="dpo", val_size=.25)
            self.assertIsNone(bundle.inspect_bundle(self.root))
            self.assertEqual(bundle.apply_bundle_args(dict(args)), args)
        for other in (None, "ONLINE", "REMOTE:example"):
            self.assertIsNone(bundle.inspect_bundle(other))

    def test_file_tampering_or_missing_manifest_cannot_downgrade_to_ordinary_dataset(self):
        path = bundle.import_bundle(self.archive(example()), self.root)
        target = path / "dpo_train.json"
        target.write_bytes(b"[]")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            bundle.apply_bundle_args(dict(dataset_dir=path, stage="dpo", dataset="dpo_train"))
        with self.assertRaises(ValueError):
            bundle.import_bundle(self.path, self.root)
        self.assertEqual(target.read_bytes(), b"[]")
        (path / "manifest.json").unlink()
        with self.assertRaises(ValueError):
            bundle.inspect_bundle(path)

    def test_reject_duplicate_malformed_and_oversize_archives(self):
        self.path.write_bytes(b"not-a-zip")
        with self.assertRaises(ValueError):
            bundle.import_bundle(self.path, self.root)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            self.reject(example(False), extra="dpo_train.json")
        with patch.object(bundle, "MAX_BYTES", 50):
            self.reject(example())
        files = example()
        files["manifest.json"] = b'{"format":"other","format":"llamafactory"}'
        self.reject(files)
        files["manifest.json"] = encode({"format": "trl"})
        self.reject(files)

    def test_no_path_traversal_symlinks_or_unregistered_files(self):
        for extra in ("../outside", "C:/other/file.json", "audit.jsonl", "folder/name.json", "logs\\note"):
            self.reject(example(False), extra=extra)
        link = zipfile.ZipInfo("dpo_eval.json")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        files = example()
        files[link] = files.pop("dpo_eval.json")
        self.reject(files)
        self.assertFalse((self.root.parent / "outside").exists())

    def test_reject_mismatched_registry_or_counts(self):
        for edit in ({"ranking": False}, {"ranking": 1}, {"columns": {}}, {"file_name": "../outside"},
                     {"script_url": "other"}):
            files = example()
            mapping = json.loads(files["dataset_info.json"])
            mapping["dpo_train"].update(edit)
            files["dataset_info.json"] = encode(mapping)
            self.reject(files)
        files = example()
        info = json.loads(files["manifest.json"])
        info["files"]["dpo_eval.json"]["rows"] = 2
        files["manifest.json"] = encode(info)
        self.reject(files)
        files = example()
        files["dpo_train.json"] = b"[]"
        self.reject(files)

    def test_reject_bad_pair_or_cross_split_copy_even_with_valid_hash(self):
        original = json.loads(example()["dpo_train.json"])[0]
        for changes in ({"instruction": " \n" + original["instruction"] + "\r\n"},
                        {"chosen": original["rejected"]}, {"chosen": " "}, {"system": None},
                        {"metadata": "unexpected"}):
            files = example()
            name = "dpo_eval.json"
            row = json.loads(files[name])[0]
            row.update(changes)
            files[name] = encode([row])
            info = json.loads(files["manifest.json"])
            info["files"][name]["sha256"] = hashlib.sha256(files[name]).hexdigest()
            files["manifest.json"] = encode(info)
            self.reject(files)

    def test_duplicate_and_reversed_preferences_are_rejected(self):
        for reverse in (False, True):
            files = example(False)
            name = "dpo_train.json"
            first = json.loads(files[name])[0]
            second = dict(first)
            if reverse:
                second["chosen"], second["rejected"] = second["rejected"], second["chosen"]
            files[name] = encode([first, second])
            info = json.loads(files["manifest.json"])
            info["pairs"] = info["train_pairs"] = 2
            info["files"][name] = {"rows": 2, "sha256": hashlib.sha256(files[name]).hexdigest()}
            files["manifest.json"] = encode(info)
            self.reject(files)

    def test_write_failure_cleans_staging_only(self):
        self.root.mkdir()
        sibling = self.root / "保留.txt"
        sibling.write_bytes(b"untouched")
        archive = self.archive(example())
        with patch("pathlib.Path.write_bytes", side_effect=OSError("full")), self.assertRaises(ValueError):
            bundle.import_bundle(archive, self.root)
        self.assertEqual(list(self.root.iterdir()), [sibling])
        self.assertEqual(sibling.read_bytes(), b"untouched")


if __name__ == "__main__":
    unittest.main()
