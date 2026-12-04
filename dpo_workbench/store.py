"""Transactional local storage; no dependency on a model or game runtime."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import threading
from urllib.parse import urlsplit
import uuid

from .providers import default_enable_thinking


class ValidationError(ValueError):
    pass


class NotFound(KeyError):
    pass


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def uid():
    return uuid.uuid4().hex


def text_field(value, name, limit=200000, required=False):
    if not isinstance(value, str):
        raise ValidationError(f"{name}必须是文本")
    if len(value) > limit or (required and not value.strip()):
        raise ValidationError(f"{name}不能为空且不能超过 {limit} 字" if required else f"{name}不能超过 {limit} 字")
    return value


def normalized(text):
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def prompt_key(system_prompt, prompt):
    return hashlib.sha256(json.dumps([normalized(system_prompt), normalized(prompt)], ensure_ascii=False).encode()).hexdigest()


def ratio_value(value):
    try:
        ratio = float(value)
    except (ValueError, TypeError):
        raise ValidationError("验证集比例必须是 0 到 0.5 之间的数字") from None
    if not math.isfinite(ratio) or not 0 <= ratio <= .5:
        raise ValidationError("验证集比例必须在 0 到 0.5 之间")
    return ratio


class Store:
    def __init__(self, data_dir):
        self.data_dir = Path(data_dir).resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "workbench.sqlite3"
        self._secret_lock = threading.RLock()
        self._secrets = {}
        self._secret_urls = {}
        # Deployment may install an ignored local credentials file. UI keys stay in memory.
        local_keys = self.data_dir / "credentials.local.json"
        if local_keys.exists():
            secrets = json.loads(local_keys.read_text(encoding="utf-8-sig"))
            if isinstance(secrets, dict):
                for key, value in secrets.items():
                    if isinstance(key, str) and isinstance(value, dict) and isinstance(value.get("api_key"), str) and isinstance(value.get("base_url"), str):
                        self._secrets[key] = value["api_key"]
                        self._secret_urls[key] = value["base_url"].rstrip("/")
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS cases (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, prompt TEXT NOT NULL,
                    system_prompt TEXT NOT NULL, tags TEXT NOT NULL,
                    prompt_hash TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS candidates (
                    id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id),
                    content TEXT NOT NULL, source TEXT NOT NULL, model TEXT NOT NULL,
                    label TEXT NOT NULL CHECK(label IN ('pending','good','bad','neutral')),
                    note TEXT NOT NULL, metadata TEXT NOT NULL, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pairs (
                    id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id),
                    chosen_id TEXT NOT NULL REFERENCES candidates(id),
                    rejected_id TEXT NOT NULL REFERENCES candidates(id),
                    note TEXT NOT NULL, created_at TEXT NOT NULL,
                    UNIQUE(chosen_id, rejected_id), CHECK(chosen_id <> rejected_id)
                );
                CREATE TABLE IF NOT EXISTS providers (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, base_url TEXT NOT NULL,
                    model TEXT NOT NULL, api_key_env TEXT NOT NULL,
                    temperature REAL NOT NULL, max_tokens INTEGER NOT NULL, timeout REAL NOT NULL,
                    enable_thinking INTEGER CHECK(enable_thinking IN (0,1))
                );
                CREATE TABLE IF NOT EXISTS reviews (
                    id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id),
                    action TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS candidates_case ON candidates(case_id);
                CREATE INDEX IF NOT EXISTS pairs_case ON pairs(case_id);
                CREATE INDEX IF NOT EXISTS cases_prompt_hash ON cases(prompt_hash);
            """)
            provider_columns = {row["name"] for row in db.execute("PRAGMA table_info(providers)")}
            if "enable_thinking" not in provider_columns:
                db.execute("ALTER TABLE providers ADD COLUMN enable_thinking INTEGER CHECK(enable_thinking IN (0,1))")
                # Migrate existing Flash configurations once; preserve later explicit
                # choices, including NULL meaning the provider's default behavior.
                for row in db.execute("SELECT id,base_url,model FROM providers").fetchall():
                    thinking = default_enable_thinking(row["base_url"], row["model"])
                    if thinking is not None:
                        db.execute("UPDATE providers SET enable_thinking=? WHERE id=?", (int(thinking), row["id"]))

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.db_path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=15000")
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _case(row):
        item = dict(row)
        item["tags"] = json.loads(item["tags"])
        return item

    @staticmethod
    def _candidate(row):
        item = dict(row)
        item["metadata"] = json.loads(item["metadata"])
        return item

    @staticmethod
    def _find(db, table, identifier):
        # table is always an internal constant.
        row = db.execute(f"SELECT * FROM {table} WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise NotFound("记录不存在")
        return row

    @staticmethod
    def _audit(db, case_id, action, payload):
        db.execute("INSERT INTO reviews VALUES (?,?,?,?,?)", (uid(), case_id, action, json.dumps(payload, ensure_ascii=False), now()))
        db.execute("UPDATE cases SET updated_at=? WHERE id=?", (now(), case_id))

    @staticmethod
    def _tags(value):
        if not isinstance(value, list) or len(value) > 20:
            raise ValidationError("标签必须是数组，最多 20 个")
        return list(dict.fromkeys(text_field(x, "标签", 60, True).strip() for x in value))

    def _insert_case(self, db, data):
        if not isinstance(data, dict):
            raise ValidationError("输入记录必须是对象")
        prompt = text_field(data.get("prompt", ""), "初始输入", required=True)
        system = text_field(data.get("system_prompt", ""), "系统提示词", 40000)
        title = text_field(data.get("title") or prompt.strip()[:50], "标题", 160, True)
        tags = self._tags(data.get("tags", []))
        identifier, stamp = uid(), now()
        db.execute("INSERT INTO cases VALUES (?,?,?,?,?,?,?,?)", (identifier, title, prompt, system, json.dumps(tags, ensure_ascii=False), prompt_key(system, prompt), stamp, stamp))
        self._audit(db, identifier, "case_created", {})
        return identifier

    def create_case(self, data):
        with self.connect() as db:
            identifier = self._insert_case(db, data)
        return self.get_case(identifier)

    def update_case(self, identifier, data):
        if not isinstance(data, dict) or set(data) - {"title", "tags"}:
            raise ValidationError("只能编辑标题和标签；修改输入请新建记录")
        with self.connect() as db:
            row = self._find(db, "cases", identifier)
            title = text_field(data.get("title", row["title"]), "标题", 160, True)
            tags = self._tags(data.get("tags", json.loads(row["tags"])))
            db.execute("UPDATE cases SET title=?,tags=? WHERE id=?", (title, json.dumps(tags, ensure_ascii=False), identifier))
            self._audit(db, identifier, "case_updated", {"title": title, "tags": tags})
        return self.get_case(identifier)

    def get_case(self, identifier):
        with self.connect() as db:
            case = self._case(self._find(db, "cases", identifier))
            candidates = [self._candidate(r) for r in db.execute("SELECT * FROM candidates WHERE case_id=? ORDER BY created_at,rowid", (identifier,))]
            pairs = [dict(r) for r in db.execute("SELECT * FROM pairs WHERE case_id=? ORDER BY created_at,rowid", (identifier,))]
        return {"case": case, "candidates": candidates, "pairs": pairs}

    def list_cases(self, search="", status="all"):
        if status not in ("all", "pending", "ready"):
            raise ValidationError("未知筛选状态")
        with self.connect() as db:
            rows = db.execute("""SELECT c.*,
                (SELECT COUNT(*) FROM candidates r WHERE r.case_id=c.id) candidate_count,
                (SELECT COUNT(*) FROM candidates r WHERE r.case_id=c.id AND r.label='pending') pending_count,
                (SELECT COUNT(*) FROM pairs p WHERE p.case_id=c.id) pair_count
                FROM cases c ORDER BY c.updated_at DESC,c.rowid DESC""")
            items = [self._case(row) for row in rows]
        keyword = search.casefold().strip()
        return [c for c in items if (not keyword or keyword in (c["title"] + "\n" + c["prompt"] + "\n" + " ".join(c["tags"])).casefold()) and (status == "all" or (status == "ready" and c["pair_count"] > 0) or (status == "pending" and (c["pending_count"] > 0 or c["pair_count"] == 0)))]

    def _insert_candidate(self, db, case_id, data):
        self._find(db, "cases", case_id)
        if not isinstance(data, dict):
            raise ValidationError("候选回答必须是对象")
        content = text_field(data.get("content", ""), "候选回答", required=True)
        source = text_field(data.get("source", "manual"), "来源", 100, True)
        model = text_field(data.get("model", ""), "模型名称", 200)
        label = data.get("label", "pending")
        if label not in ("pending", "good", "bad", "neutral"):
            raise ValidationError("无效标注")
        note = text_field(data.get("note", ""), "评审备注", 10000)
        metadata = data.get("metadata", {})
        if not isinstance(metadata, dict):
            raise ValidationError("来源信息必须是对象")
        packed = json.dumps(metadata, ensure_ascii=False, allow_nan=False)
        if len(packed) > 30000:
            raise ValidationError("来源信息过长")
        existing = db.execute("SELECT content FROM candidates WHERE case_id=?", (case_id,))
        if any(normalized(r["content"]) == normalized(content) for r in existing):
            raise ValidationError("该输入下已经存在相同回答")
        identifier = uid()
        db.execute("INSERT INTO candidates VALUES (?,?,?,?,?,?,?,?,?)", (identifier, case_id, content, source, model, label, note, packed, now()))
        self._audit(db, case_id, "candidate_added", {"candidate_id": identifier, "label": label})
        return identifier

    def add_candidate(self, case_id, data):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._insert_candidate(db, case_id, data)
        return self.get_case(case_id)

    def label_candidate(self, identifier, data):
        if not isinstance(data, dict) or set(data) - {"label", "note"}:
            raise ValidationError("只能修改候选回答的标注和备注")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._find(db, "candidates", identifier)
            label = data.get("label", row["label"])
            if label not in ("pending", "good", "bad", "neutral"):
                raise ValidationError("无效标注")
            note = text_field(data.get("note", row["note"]), "评审备注", 10000)
            invalid = []
            if label != row["label"]:
                invalid = [r["id"] for r in db.execute("SELECT id FROM pairs WHERE chosen_id=? OR rejected_id=?", (identifier, identifier))]
                db.execute("DELETE FROM pairs WHERE chosen_id=? OR rejected_id=?", (identifier, identifier))
            db.execute("UPDATE candidates SET label=?,note=? WHERE id=?", (label, note, identifier))
            self._audit(db, row["case_id"], "candidate_reviewed", {"candidate_id": identifier, "old_label": row["label"], "label": label, "note": note, "invalidated_pairs": invalid})
        return self.get_case(row["case_id"])

    def _delete_candidate_dependencies(self, db, identifier):
        """Subclass hook for records that point at a candidate."""

    def _delete_case_dependencies(self, db, identifier):
        """Subclass hook for records that point at a case."""
        return {}

    def candidate_case_id(self, identifier):
        with self.connect() as db:
            return self._find(db, "candidates", identifier)["case_id"]

    def delete_candidate(self, identifier):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._find(db, "candidates", identifier)
            case_id = row["case_id"]
            pair_ids = [pair["id"] for pair in db.execute(
                "SELECT id FROM pairs WHERE chosen_id=? OR rejected_id=?", (identifier, identifier))]
            db.execute("DELETE FROM pairs WHERE chosen_id=? OR rejected_id=?", (identifier, identifier))
            self._delete_candidate_dependencies(db, identifier)
            db.execute("DELETE FROM candidates WHERE id=?", (identifier,))
            self._audit(db, case_id, "candidate_removed", {
                "candidate_id": identifier, "removed_pair_ids": pair_ids,
            })
        return self.get_case(case_id)

    def delete_case(self, identifier):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._find(db, "cases", identifier)
            candidates = db.execute("SELECT COUNT(*) FROM candidates WHERE case_id=?", (identifier,)).fetchone()[0]
            pairs = db.execute("SELECT COUNT(*) FROM pairs WHERE case_id=?", (identifier,)).fetchone()[0]
            dependencies = self._delete_case_dependencies(db, identifier)
            db.execute("DELETE FROM pairs WHERE case_id=?", (identifier,))
            db.execute("DELETE FROM candidates WHERE case_id=?", (identifier,))
            db.execute("DELETE FROM reviews WHERE case_id=?", (identifier,))
            db.execute("DELETE FROM cases WHERE id=?", (identifier,))
        return {"deleted_case_id": identifier, "removed_candidates": candidates,
                "removed_pairs": pairs, **dependencies}

    def add_pair(self, case_id, data):
        if not isinstance(data, dict):
            raise ValidationError("偏好对必须是对象")
        chosen_id, rejected_id = data.get("chosen_id"), data.get("rejected_id")
        if not isinstance(chosen_id, str) or not isinstance(rejected_id, str) or chosen_id == rejected_id:
            raise ValidationError("请选择两个不同的候选回答")
        note = text_field(data.get("note", ""), "偏好理由", 10000)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            case = self._find(db, "cases", case_id)
            chosen = self._find(db, "candidates", chosen_id)
            rejected = self._find(db, "candidates", rejected_id)
            if chosen["case_id"] != case_id or rejected["case_id"] != case_id:
                raise ValidationError("偏好对必须来自同一输入")
            if chosen["label"] != "good" or rejected["label"] != "bad":
                raise ValidationError("请先将优选标为好、劣选标为差，再确认偏好对")
            chosen_text, rejected_text = normalized(chosen["content"]), normalized(rejected["content"])
            if chosen_text == rejected_text:
                raise ValidationError("相同回答不能组成偏好对")
            existing = db.execute("""SELECT a.content chosen, b.content rejected FROM pairs p
                JOIN cases c ON c.id=p.case_id JOIN candidates a ON a.id=p.chosen_id
                JOIN candidates b ON b.id=p.rejected_id WHERE c.prompt_hash=?""", (case["prompt_hash"],))
            for row in existing:
                pair = (normalized(row["chosen"]), normalized(row["rejected"]))
                if pair == (chosen_text, rejected_text):
                    raise ValidationError("相同输入与回答的偏好对已存在，无需重复确认")
                if pair == (rejected_text, chosen_text):
                    raise ValidationError("相同输入已有相反偏好，请先撤销旧偏好对")
            identifier = uid()
            db.execute("INSERT INTO pairs VALUES (?,?,?,?,?,?)", (identifier, case_id, chosen_id, rejected_id, note, now()))
            self._audit(db, case_id, "pair_confirmed", {"pair_id": identifier, "chosen_id": chosen_id, "rejected_id": rejected_id, "note": note})
        return self.get_case(case_id)

    def delete_pair(self, identifier):
        with self.connect() as db:
            row = self._find(db, "pairs", identifier)
            db.execute("DELETE FROM pairs WHERE id=?", (identifier,))
            self._audit(db, row["case_id"], "pair_removed", dict(row))
        return self.get_case(row["case_id"])

    def stats(self):
        with self.connect() as db:
            result = {table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in ("cases", "candidates", "pairs")}
            result["pending"] = db.execute("SELECT COUNT(*) FROM candidates WHERE label='pending'").fetchone()[0]
        return result

    def import_items(self, items):
        if not isinstance(items, list) or not 1 <= len(items) <= 500:
            raise ValidationError("一次导入 1 到 500 条输入记录")
        identifiers = []
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for index, item in enumerate(items):
                try:
                    case_id = self._insert_case(db, item)
                    candidates = item.get("candidates", [])
                    if not isinstance(candidates, list) or len(candidates) > 100:
                        raise ValidationError("每条输入的候选回答必须是数组，最多 100 个")
                    for candidate in candidates:
                        self._insert_candidate(db, case_id, candidate)
                    identifiers.append(case_id)
                except (ValidationError, TypeError, ValueError) as exc:
                    raise ValidationError(f"第 {index + 1} 条记录导入失败：{exc}") from None
        return {"imported": len(identifiers), "case_ids": identifiers}

    def _paired_rows(self):
        with self.connect() as db:
            return [dict(r) for r in db.execute("""SELECT p.*,c.title,c.prompt,c.system_prompt,c.prompt_hash,c.tags,
                a.content chosen,b.content rejected,a.model chosen_model,b.model rejected_model,
                a.source chosen_source,b.source rejected_source,a.metadata chosen_metadata,b.metadata rejected_metadata,
                a.note chosen_note,b.note rejected_note FROM pairs p JOIN cases c ON c.id=p.case_id
                JOIN candidates a ON a.id=p.chosen_id JOIN candidates b ON b.id=p.rejected_id
                WHERE a.label='good' AND b.label='bad' ORDER BY p.created_at,p.rowid""")]

    @staticmethod
    def _split(row, ratio):
        grouping = row.get("split_hash") or row["prompt_hash"]
        return "eval" if int(grouping[:16], 16) / 2**64 < ratio else "train"

    def export_preview(self, eval_ratio=.1):
        ratio = ratio_value(eval_ratio)
        rows = self._paired_rows()
        count = len({r["case_id"] for r in rows})
        eval_count = sum(self._split(r, ratio) == "eval" for r in rows)
        groups = {r.get("split_hash") or r["prompt_hash"] for r in rows}
        return {"pairs": len(rows), "train_pairs": len(rows) - eval_count, "eval_pairs": eval_count, "cases": count, "excluded_cases": self.stats()["cases"] - count, "groups": len(groups)}

    def export(self, format="trl", split="all", eval_ratio=.1):
        if format not in ("trl", "llamafactory", "audit") or split not in ("all", "train", "eval"):
            raise ValidationError("未知导出格式或数据划分")
        ratio = ratio_value(eval_ratio)
        rows = self._paired_rows()
        records = []
        for row in rows:
            partition = self._split(row, ratio)
            if split != "all" and partition != split:
                continue
            if format == "trl":
                messages = []
                if row["system_prompt"]:
                    messages.append({"role": "system", "content": row["system_prompt"]})
                messages.append({"role": "user", "content": row["prompt"]})
                record = {"prompt": messages, "chosen": [{"role": "assistant", "content": row["chosen"]}], "rejected": [{"role": "assistant", "content": row["rejected"]}]}
            elif format == "llamafactory":
                record = {"instruction": row["prompt"], "input": "", "system": row["system_prompt"], "chosen": row["chosen"], "rejected": row["rejected"]}
            else:
                record = dict(row)
                record["split"] = partition
                record["schema_version"] = 1
                for field in ("tags", "chosen_metadata", "rejected_metadata"):
                    record[field] = json.loads(record[field])
                with self.connect() as db:
                    record["review_history"] = [dict(r) for r in db.execute("SELECT action,payload,created_at FROM reviews WHERE case_id=? ORDER BY created_at,rowid", (row["case_id"],))]
                for event in record["review_history"]:
                    event["payload"] = json.loads(event["payload"])
            records.append(record)
        return records

    def save_provider(self, data):
        if not isinstance(data, dict):
            raise ValidationError("模型配置必须是对象")
        identifier = data.get("id") or uid()
        if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", identifier):
            raise ValidationError("无效配置编号")
        name = text_field(data.get("name", ""), "配置名称", 100, True)
        base = text_field(data.get("base_url", ""), "接口地址", 1000, True).strip().rstrip("/")
        try:
            url = urlsplit(base)
            port = url.port
        except ValueError:
            raise ValidationError("接口地址格式错误") from None
        if not url.hostname or url.scheme not in ("http", "https") or url.username or url.password or url.query or url.fragment:
            raise ValidationError("请输入不含密钥、查询参数或账号信息的 HTTP(S) 接口地址")
        if url.scheme != "https" and url.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise ValidationError("云端接口必须使用 HTTPS，本机服务允许 HTTP")
        model = text_field(data.get("model", ""), "模型名称", 200, True).strip()
        env = text_field(data.get("api_key_env", "DPO_API_KEY"), "环境变量名称", 100).strip()
        if env and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", env):
            raise ValidationError("密钥环境变量名称无效")
        values = {}
        for field, default, low, high in (("temperature", .7, 0, 2), ("max_tokens", 4096, 1, 65536), ("timeout", 120, 10, 180)):
            value = data.get(field, default)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
                raise ValidationError(f"{field} 必须在 {low} 到 {high} 之间")
            if field == "max_tokens" and int(value) != value:
                raise ValidationError("max_tokens 必须为整数")
            values[field] = int(value) if field == "max_tokens" else value
        secret = data.get("api_key")
        if "enable_thinking" in data and data["enable_thinking"] is not None and not isinstance(data["enable_thinking"], bool):
            raise ValidationError("思考模式必须为开启、关闭或接口默认")
        if secret is not None:
            text_field(secret, "API Key", 2000)
            if any(c in secret for c in "\r\n"):
                raise ValidationError("API Key 中不能包含换行")
        with self.connect() as db:
            previous = db.execute("SELECT base_url,enable_thinking FROM providers WHERE id=?", (identifier,)).fetchone()
            thinking = data.get("enable_thinking", previous["enable_thinking"] if previous else default_enable_thinking(base, model))
            db.execute("""INSERT INTO providers (id,name,base_url,model,api_key_env,temperature,max_tokens,timeout,enable_thinking)
                VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,base_url=excluded.base_url,
                model=excluded.model,api_key_env=excluded.api_key_env,temperature=excluded.temperature,
                max_tokens=excluded.max_tokens,timeout=excluded.timeout,enable_thinking=excluded.enable_thinking""",
                (identifier, name, base, model, env, values["temperature"], values["max_tokens"], values["timeout"], thinking))
        with self._secret_lock:
            if previous and previous["base_url"] != base:
                self._secrets.pop(identifier, None)
                self._secret_urls.pop(identifier, None)
            if secret:  # A blank form on an edit preserves the existing session key.
                self._secrets[identifier] = secret.strip()
                self._secret_urls[identifier] = base
        return self.get_provider(identifier)

    def get_provider(self, identifier, include_secret=False):
        with self.connect() as db:
            result = dict(self._find(db, "providers", identifier))
        if result["enable_thinking"] is not None:
            result["enable_thinking"] = bool(result["enable_thinking"])
        with self._secret_lock:
            secret = self._secrets.get(identifier, "") if self._secret_urls.get(identifier) == result["base_url"] else ""
        result["key_configured"] = bool(secret or os.getenv(result["api_key_env"], ""))
        if include_secret:
            result["api_key"] = secret
        return result

    def list_providers(self):
        with self.connect() as db:
            ids = [r["id"] for r in db.execute("SELECT id FROM providers ORDER BY rowid")]
        return [self.get_provider(identifier) for identifier in ids]

    def delete_provider(self, identifier):
        with self.connect() as db:
            self._find(db, "providers", identifier)
            db.execute("DELETE FROM providers WHERE id=?", (identifier,))
        with self._secret_lock:
            self._secrets.pop(identifier, None)
            self._secret_urls.pop(identifier, None)
