"""Local-only import and split protection for workbench LLaMA-Factory archives."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory
import zipfile
import zlib


MAX_BYTES = 128 * 1024 * 1024
META_BYTES = 256 * 1024
PREFIX = "km-dpo-"
MANIFEST = "manifest.json"
REGISTRY = "dataset_info.json"
TRAIN = "dpo_train.json"
EVAL = "dpo_eval.json"
COLUMNS = {"prompt": "instruction", "query": "input", "system": "system",
           "chosen": "chosen", "rejected": "rejected"}


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("JSON 中出现重复字段")
        result[key] = value
    return result


def _json(raw, name):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{name} 必须是字段唯一的 UTF-8 JSON 文件。") from exc


def _validate_manifest(info):
    if not isinstance(info, dict) or info.get("format") != "llamafactory":
        raise ValueError("请选择偏好工作台导出的 LLaMA-Factory 训练包。")
    if not isinstance(info.get("revision"), str) or not re.fullmatch("[0-9a-f]{64}", info["revision"]):
        raise ValueError("训练包批次号无效。")
    counts = ("pairs", "train_pairs", "eval_pairs", "groups", "train_groups", "eval_groups")
    if any(type(info.get(key)) is not int or info[key] < 0 for key in counts):
        raise ValueError("训练包清单中的条数或组数无效。")
    if (not info["train_pairs"] or info["train_pairs"] + info["eval_pairs"] != info["pairs"]
            or info["train_groups"] + info["eval_groups"] != info["groups"]
            or any(not (0 < info[f"{s}_groups"] <= info[f"{s}_pairs"]
                        or info[f"{s}_groups"] == info[f"{s}_pairs"] == 0) for s in ("train", "eval"))):
        raise ValueError("训练包的训练、验证条数或分组数不一致。")
    names = {TRAIN, EVAL} if info["eval_pairs"] else {TRAIN}
    if not isinstance(info.get("files"), dict) or set(info["files"]) != names:
        raise ValueError("清单中的文件与数据划分不一致。")
    return names


def _digest(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    try:
        return hashlib.sha256(text.encode("utf-8")).digest()
    except UnicodeEncodeError as exc:
        raise ValueError("训练样本包含无效字符。") from exc


def _validate_files(info, names, read):
    registry = _json(read(REGISTRY), REGISTRY)
    expected = {name[:-5]: {"file_name": name, "ranking": True, "columns": COLUMNS} for name in names}
    if registry != expected or any(entry["ranking"] is not True for entry in registry.values()):
        raise ValueError("dataset_info.json 的数据集、文件名或偏好列映射不正确。")

    prompts = {}
    pairs = set()
    for name in sorted(names):
        data = read(name)
        spec = info["files"][name]
        if not isinstance(spec, dict) or spec.get("sha256") != hashlib.sha256(data).hexdigest():
            raise ValueError(f"{name} 的 SHA-256 校验失败，请重新导出训练包。")
        rows = _json(data, name)
        if (not isinstance(rows, list) or type(spec.get("rows")) is not int
                or len(rows) != spec["rows"] or len(rows) != info["train_pairs" if name == TRAIN else "eval_pairs"]):
            raise ValueError(f"{name} 的样本条数与清单不一致。")
        for number, row in enumerate(rows, 1):
            if (not isinstance(row, dict) or row.keys() != set(COLUMNS.values())
                    or not all(isinstance(value, str) for value in row.values()) or row["input"] != ""
                    or not all(row[k].strip() for k in ("instruction", "chosen", "rejected"))):
                raise ValueError(f"{name} 第 {number} 条的输入或偏好回答格式不正确。")
            prompt = (_digest(row["system"]), _digest(row["instruction"]))
            if prompts.setdefault(prompt, name) != name:
                raise ValueError("训练集与验证集包含相同输入，请在偏好工作台重新分组导出。")
            good, bad = _digest(row["chosen"]), _digest(row["rejected"])
            pair = (prompt, min(good, bad), max(good, bad))
            if good == bad or pair in pairs:
                raise ValueError(f"{name} 第 {number} 条的回答相同，或存在重复、相反的偏好。")
            pairs.add(pair)


def _read_file(directory, name, remaining):
    path = directory / name
    limit = min(remaining, META_BYTES) if name in (MANIFEST, REGISTRY) else remaining
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError(f"{name} 缺失、不是普通文件或超过大小限制。")
    with path.open("rb") as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ValueError("训练包解压后总量不得超过 128 MiB。")
    return data


def inspect_bundle(directory):
    """Recheck a managed directory before use. Ordinary datasets remain untouched."""
    if not directory or str(directory) == "ONLINE" or str(directory).startswith("REMOTE:"):
        return None
    directory = Path(directory)
    managed = bool(re.fullmatch(PREFIX + "[0-9a-f]{16}", directory.name))
    if not managed and not (directory / MANIFEST).is_file():
        return None
    remaining = MAX_BYTES

    def read(name):
        nonlocal remaining
        data = _read_file(directory, name, remaining)
        remaining -= len(data)
        return data

    try:
        try:
            info = _json(read(MANIFEST), MANIFEST)
        except ValueError:
            if managed or (directory / TRAIN).exists():
                raise
            return None
        if not managed and not (isinstance(info, dict) and "train_pairs" in info
                                and (info.get("format") == "llamafactory" or (directory / TRAIN).exists())):
            return None
        names = _validate_manifest(info)
        if managed and directory.name != PREFIX + info["revision"][:16]:
            raise ValueError("训练目录与清单中的批次号不一致。")
        if EVAL not in names and (directory / EVAL).exists():
            raise ValueError("仅训练批次中存在清单未登记的验证文件。")
        _validate_files(info, names, read)
        return info
    except OSError as exc:
        raise ValueError("无法读取训练包目录，请确认文件完整且可读。") from exc


def import_bundle(zip_path, root):
    """Validate before publication. Never extract user-provided paths."""
    if not zip_path:
        raise ValueError("请先选择工作台导出的 LLaMA-Factory 训练包 ZIP。")
    try:
        source = Path(zip_path)
        if not source.is_file() or source.stat().st_size > MAX_BYTES + 1024 * 1024:
            raise ValueError("请选择本地 ZIP 文件，训练包解压后总量不得超过 128 MiB。")
        with zipfile.ZipFile(source) as archive:
            members = archive.infolist()
            names = {m.filename for m in members}
            if len(names) != len(members) or len(names) not in (3, 4) or MANIFEST not in names:
                raise ValueError("训练包缺少清单，或包含多余、重复的文件。")
            if sum(m.file_size for m in members) > MAX_BYTES:
                raise ValueError("训练包解压后总量不得超过 128 MiB。")
            for m in members:
                if (m.orig_filename != m.filename or m.filename not in (MANIFEST, REGISTRY, TRAIN, EVAL)
                        or m.flag_bits & 1 or stat.S_IFMT(m.external_attr >> 16) not in (0, stat.S_IFREG)
                        or m.compress_type not in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED)
                        or (m.filename in (REGISTRY, MANIFEST) and m.file_size > META_BYTES)):
                    raise ValueError("仅支持工作台的 LLaMA-Factory ZIP，请勿添加目录、链接或其他文件。")
            info = _json(archive.read(MANIFEST), MANIFEST)
            datasets = _validate_manifest(info)
            if names != datasets | {REGISTRY, MANIFEST}:
                raise ValueError("训练包文件与清单不一致。")
            _validate_files(info, datasets, archive.read)
            root = Path(root)
            root.mkdir(parents=True, exist_ok=True)
            destination = root / (PREFIX + info["revision"][:16])
            if destination.exists() or destination.is_symlink():
                if (destination.is_symlink() or destination.resolve().parent != root.resolve()
                        or inspect_bundle(destination) != info):
                    raise ValueError("已有同名批次且内容不一致，未覆盖原目录。")
                return destination
            with TemporaryDirectory(dir=root, prefix=".dpo-import-") as temporary:
                staging = Path(temporary) / destination.name
                staging.mkdir()
                for name in names:
                    (staging / name).write_bytes(archive.read(name))
                os.rename(staging, destination)
            return destination
    except (OSError, zipfile.BadZipFile, RuntimeError, EOFError, UnicodeError, zlib.error) as exc:
        raise ValueError("训练包损坏、无法读取或目标目录不可写，未覆盖已有批次。") from exc


def apply_bundle_args(args):
    """Pin both splits at the end of argument assembly, for preview and launch."""
    info = inspect_bundle(args.get("dataset_dir"))
    if info is None:
        return args
    selected = args.get("dataset")
    if isinstance(selected, str):
        selected = [key.strip() for key in selected.split(",")]
    if not isinstance(selected, (list, tuple)) or list(selected) != ["dpo_train"]:
        raise ValueError("工作台训练包只能选择 dpo_train，禁止将 dpo_eval 用作训练数据。")
    if args.get("stage") != "dpo":
        return args
    expected = "dpo_eval" if info["eval_pairs"] else None
    if args.get("eval_dataset") and args["eval_dataset"] not in (expected, [expected]):
        raise ValueError("请移除自定义验证集，工作台训练包使用导出时的固定分组。")
    args["dataset"] = "dpo_train"
    args["val_size"] = 0
    args.pop("eval_steps", None)
    if expected:
        args.update(eval_dataset=expected, do_eval=True, eval_strategy="epoch")
        args.setdefault("per_device_eval_batch_size", args.get("per_device_train_batch_size", 1))
    else:
        args.pop("eval_dataset", None)
        args.update(do_eval=False, eval_strategy="no")
    return args
