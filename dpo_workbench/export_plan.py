"""A single, reproducible partition of confirmed preferences for preview and download."""
from __future__ import annotations

from collections import defaultdict
from graphlib import CycleError, TopologicalSorter
import hashlib
import io
import json
import zipfile


def normalized(text):
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def _assign_groups(rows):
    # A copied prompt can join two otherwise independent scenario groups. Use
    # connected components, preferring the original scenario key over a prompt key.
    parents = {}

    def root(key):
        parents.setdefault(key, key)
        while parents[key] != key:
            parents[key] = parents[parents[key]]
            key = parents[key]
        return key

    original = set()
    for row in rows:
        prompt = root((1, row["prompt_hash"]))
        group = row.get("split_hash")
        original.add(group or row["prompt_hash"])
        if group:
            scenario = root((0, group))
            parents[max(prompt, scenario)] = min(prompt, scenario)
    for row in rows:
        row["effective_split_hash"] = root((1, row["prompt_hash"]))[1]
    return len(original)


def _cyclic_cases(rows):
    # Flag non-transitive preferences for review without changing human labels.
    by_prompt = defaultdict(list)
    for row in rows:
        by_prompt[row["prompt_hash"]].append(row)
    cases = []
    for same_input in by_prompt.values():
        if len(same_input) < 2:
            continue
        graph = TopologicalSorter()
        for row in same_input:
            graph.add(normalized(row["chosen"]), normalized(row["rejected"]))
        try:
            graph.prepare()
        except CycleError:
            cases.extend(row["case_id"] for row in same_input)
    return list(dict.fromkeys(cases))


class ExportPlan:
    def __init__(self, rows, ratio, case_count):
        self.rows = rows
        self.ratio = ratio
        original_count = _assign_groups(rows)
        groups = {r["effective_split_hash"] for r in rows}
        evaluation = {g for g in groups if int(g[:16], 16) / 2**64 < ratio}
        # Keep the original hash assignment unless it leaves one side empty.
        if len(groups) < 2:
            evaluation.clear()
        elif ratio > 0 and not evaluation:
            evaluation.add(min(groups))
        elif evaluation == groups:
            evaluation.remove(max(groups))
        revision = hashlib.sha256(f"v2:{ratio}".encode())
        for row in rows:
            group = row["effective_split_hash"]
            row["split"] = "eval" if group in evaluation else "train"
            revision.update(f'{row["id"]}:{group}:{row["split"]}\n'.encode())
        count = len({r["case_id"] for r in rows})
        eval_count = sum(r["split"] == "eval" for r in rows)
        self.preview = {
            "pairs": len(rows), "train_pairs": len(rows) - eval_count, "eval_pairs": eval_count,
            "cases": count, "excluded_cases": case_count - count, "groups": len(groups),
            "train_groups": len(groups) - len(evaluation), "eval_groups": len(evaluation),
            "merged_groups": original_count - len(groups), "revision": revision.hexdigest(),
            "cyclic_case_ids": _cyclic_cases(rows),
        }

    def records(self, format, split):
        records = []
        for row in self.rows:
            if split != "all" and row["split"] != split:
                continue
            if format == "trl":
                messages = []
                if row["system_prompt"]:
                    messages.append({"role": "system", "content": row["system_prompt"]})
                messages.append({"role": "user", "content": row["prompt"]})
                record = {"prompt": messages,
                          "chosen": [{"role": "assistant", "content": row["chosen"]}],
                          "rejected": [{"role": "assistant", "content": row["rejected"]}]}
            elif format == "llamafactory":
                record = {"instruction": row["prompt"], "input": "", "system": row["system_prompt"],
                          "chosen": row["chosen"], "rejected": row["rejected"]}
            elif format == "audit":
                record = dict(row, schema_version=1)
                for field in ("tags", "chosen_metadata", "rejected_metadata"):
                    record[field] = json.loads(record[field])
            else:
                raise ValueError("未知导出格式")
            records.append(record)
        return records

    def bundle(self, format):
        """One read produces both partitions. Never include the audit log."""
        buffer = io.BytesIO()
        manifest = {k: v for k, v in self.preview.items() if k != "cyclic_case_ids"}
        manifest.update(format=format, requested_eval_ratio=self.ratio,
                        review_case_count=len(self.preview["cyclic_case_ids"]), files={})
        dataset_info = {}
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for split in ("train", "eval"):
                records = self.records(format, split)
                if not records:
                    continue
                name = f"dpo_{split}"
                if format == "llamafactory":
                    filename = name + ".json"
                    payload = json.dumps(records, ensure_ascii=False)
                    dataset_info[name] = {
                        "file_name": filename, "ranking": True,
                        "columns": {"prompt": "instruction", "query": "input", "system": "system",
                                    "chosen": "chosen", "rejected": "rejected"},
                    }
                else:
                    filename = name + ".jsonl"
                    payload = "".join(json.dumps(rec, ensure_ascii=False) + "\n" for rec in records)
                data = payload.encode("utf-8")
                manifest["files"][filename] = {"rows": len(records), "sha256": hashlib.sha256(data).hexdigest()}
                archive.writestr(filename, data)
            if dataset_info:
                archive.writestr("dataset_info.json", json.dumps(dataset_info, indent=2))
            archive.writestr("manifest.json", json.dumps(manifest, indent=2))
        return buffer.getvalue()
