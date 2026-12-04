"""Immutable game-state snapshots and versioned phase prompts for the workbench."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import math
import re

from .store import Store, ValidationError, now, normalized, prompt_key, text_field, uid
from .visibility import sanitize_situation
from .analysis_agent import (ANALYSIS_INSTRUCTION, ANALYSIS_SYSTEM,
                             LEGACY_ANALYSIS_INSTRUCTION, LEGACY_ANALYSIS_SYSTEM,
                             build_analysis_prompt)


MAX_SNAPSHOT_CHARS = 1024 * 1024
MAX_PROMPT_CHARS = 200000
LEGACY_DEFAULT_SYSTEM = "你是游戏AI。只依据给定游戏态势与任务要求作答。"
LEGACY_DEFAULT_INSTRUCTION = "请根据当前游戏状态完成本阶段的任务。"
DEFAULT_SYSTEM = (
    "你是游戏AI。只依据给定游戏态势与任务要求作答，简要总结相对关系、分布、资源状态与约束，"
    "提出由输入证据支持的方案。将坐标和实体名称视为当前实例的信息，不把固定坐标或名称当作通用决策捷径；"
    "不编造缺失信息。"
)
DEFAULT_INSTRUCTION = (
    "请按“态势解读、方案、依据”三部分回答：概括可迁移的相对关系、分布、资源状态与任务约束，"
    "再给出本阶段方案，并简要说明其对应的输入证据。不要将某组固定坐标或实体名称作为通用规则，信息不足时明确指出。"
)
DEMO_JOINT_INITIAL_INSTRUCTION = (
    "请根据当前蓝方可见的游戏态势规划开局联合指挥方案：概括可迁移的相对部署关系、"
    "给出核心空域及各军种任务意图。坐标仅用于本次区域定位，优先依据已探测目标、己方资源和阶段约束。"
    "严格按系统提示词的字段要求返回一个 JSON 对象，不编造未探测目标。"
)
DEFAULT_MIDDLEWARE = {
    "ws_url": "ws://127.0.0.1:8050/ws",
    "api_base": "http://127.0.0.1:8050/ApiCtrl/api",
    "timeout": 15,
}


def _timestamp(value, name, required=False):
    """Preserve the supplied simulation clock; never infer a wall-clock value."""
    if value is None:
        value = ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if not math.isfinite(value):
            raise ValidationError(f"{name}无效")
        value = str(value)
    return text_field(value, name, 200, required).strip()


def _first_time(data, key, candidates):
    if key in data:
        return _timestamp(data[key], "想定时间" if key == "scenario_time" else "想定起始时间"), "manual"
    for source, value in candidates:
        if value is not None and value != "":
            return _timestamp(value, "想定时间" if key == "scenario_time" else "想定起始时间"), source
    return "", ""


def _elapsed_seconds(current, initial):
    if not current or not initial:
        return None
    try:
        elapsed = (datetime.fromisoformat(current.replace("Z", "+00:00"))
                   - datetime.fromisoformat(initial.replace("Z", "+00:00"))).total_seconds()
    except (ValueError, TypeError, OverflowError):
        return None
    # Clock resets are kept as snapshots, but do not become negative durations.
    return elapsed if elapsed >= 0 else None


def _default_group(scenario_name, scenario_id, digest):
    if scenario_id:
        identity = f"scenario_id:{scenario_id}"
    elif scenario_name and scenario_name != "未命名想定":
        identity = f"scenario_name:{scenario_name}"
    else:
        # Unidentified snapshots must not all collapse into one artificial scenario.
        return f"snapshot:{digest}"
    if len(identity) > 200:
        return identity[:182] + "…" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
    return identity


def _group_hash(group):
    return hashlib.sha256(group.encode("utf-8")).hexdigest()


class ScenarioStore(Store):
    def __init__(self, data_dir):
        super().__init__(data_dir)
        visibility_changed = False
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS snapshots (
                    id TEXT PRIMARY KEY, scenario_name TEXT NOT NULL, scenario_id TEXT NOT NULL,
                    scenario_time TEXT NOT NULL, start_time TEXT NOT NULL, elapsed_seconds REAL,
                    received_at TEXT NOT NULL, source TEXT NOT NULL, time_source TEXT NOT NULL,
                    time_before TEXT NOT NULL, time_after TEXT NOT NULL,
                    situation TEXT NOT NULL, digest TEXT NOT NULL UNIQUE,
                    generalization_group TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS phase_templates (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, system_prompt TEXT NOT NULL,
                    instruction TEXT NOT NULL, version INTEGER NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS case_context (
                    case_id TEXT PRIMARY KEY REFERENCES cases(id),
                    snapshot_id TEXT NOT NULL REFERENCES snapshots(id),
                    template_id TEXT NOT NULL REFERENCES phase_templates(id),
                    template_version INTEGER NOT NULL, phase_name TEXT NOT NULL,
                    instruction TEXT NOT NULL, split_hash TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS demo_trace_imports (
                    session_id TEXT NOT NULL, call_id TEXT NOT NULL,
                    case_id TEXT NOT NULL REFERENCES cases(id),
                    candidate_id TEXT NOT NULL REFERENCES candidates(id),
                    PRIMARY KEY (session_id,call_id)
                );
                CREATE INDEX IF NOT EXISTS contexts_snapshot ON case_context(snapshot_id);
            """)
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(snapshots)")}
            if "generalization_group" not in columns:
                db.execute("ALTER TABLE snapshots ADD COLUMN generalization_group TEXT NOT NULL DEFAULT ''")
            # Earlier versions stored the entire Mozi WS frame, including the
            # red-side inventory. Replace those rows before serving any read.
            # IDs stay stable so existing case_context links remain valid.
            rows = db.execute("SELECT id,scenario_name,scenario_id,scenario_time,situation,digest FROM snapshots ORDER BY rowid").fetchall()
            projected = []
            for row in rows:
                visible = sanitize_situation(json.loads(row["situation"]))
                packed = json.dumps(visible, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False)
                canonical = json.dumps({"scenario_name": row["scenario_name"],
                                        "scenario_id": row["scenario_id"],
                                        "scenario_time": row["scenario_time"],
                                        "situation": visible}, ensure_ascii=False,
                                       sort_keys=True, separators=(",", ":"), allow_nan=False)
                digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
                projected.append((row, packed, digest))
                visibility_changed |= packed != row["situation"] or digest != row["digest"]
            if visibility_changed:
                keepers = {}
                for row, _packed, digest in projected:
                    if digest in keepers:
                        db.execute("UPDATE case_context SET snapshot_id=? WHERE snapshot_id=?",
                                   (keepers[digest], row["id"]))
                        db.execute("DELETE FROM snapshots WHERE id=?", (row["id"],))
                    else:
                        keepers[digest] = row["id"]
                for row, _packed, digest in projected:
                    if keepers[digest] == row["id"]:
                        db.execute("UPDATE snapshots SET digest=? WHERE id=?",
                                   ("visibility_tmp:" + row["id"], row["id"]))
                for row, packed, digest in projected:
                    if keepers[digest] == row["id"]:
                        db.execute("UPDATE snapshots SET situation=?,digest=? WHERE id=?",
                                   (packed, digest, row["id"]))
            for snapshot in db.execute("SELECT id,scenario_name,scenario_id,digest,generalization_group FROM snapshots").fetchall():
                group = snapshot["generalization_group"] or _default_group(snapshot["scenario_name"], snapshot["scenario_id"], snapshot["digest"])
                if not snapshot["generalization_group"]:
                    db.execute("UPDATE snapshots SET generalization_group=? WHERE id=?", (group, snapshot["id"]))
                db.execute("UPDATE case_context SET split_hash=? WHERE snapshot_id=? AND split_hash<>?",
                           (_group_hash(group), snapshot["id"], _group_hash(group)))
            for identifier, name in (("phase_initial", "初始阶段"), ("phase_middle", "中间阶段"), ("phase_later", "后续阶段")):
                db.execute("INSERT OR IGNORE INTO phase_templates VALUES (?,?,?,?,?,?)",
                           (identifier, name, DEFAULT_SYSTEM, DEFAULT_INSTRUCTION, 1, now()))
                db.execute("""UPDATE phase_templates SET system_prompt=?,instruction=?,version=2,updated_at=?
                    WHERE id=? AND version=1 AND system_prompt=? AND instruction=?""", (
                        DEFAULT_SYSTEM, DEFAULT_INSTRUCTION, now(), identifier, LEGACY_DEFAULT_SYSTEM, LEGACY_DEFAULT_INSTRUCTION,
                    ))
            db.execute("INSERT OR IGNORE INTO phase_templates VALUES (?,?,?,?,?,?)", (
                "situation_analysis_initial", "态势分析 · 初始阶段", ANALYSIS_SYSTEM,
                ANALYSIS_INSTRUCTION, 1, now()))
            # Only replace the untouched built-in JSON prompt. Historical cases
            # keep their frozen system/user messages and version 1 context.
            db.execute("""UPDATE phase_templates SET system_prompt=?,instruction=?,version=2,updated_at=?
                WHERE id='situation_analysis_initial' AND version=1
                    AND system_prompt=? AND instruction=?""", (
                ANALYSIS_SYSTEM, ANALYSIS_INSTRUCTION, now(),
                LEGACY_ANALYSIS_SYSTEM, LEGACY_ANALYSIS_INSTRUCTION,
            ))
            # Retire the old built-in template without breaking historical
            # case_context foreign keys. The copied legacy row is hidden from
            # new template selection but remains available for old case reads.
            old_joint = db.execute("SELECT * FROM phase_templates WHERE id='demo_joint_initial'").fetchone()
            if old_joint is not None:
                if db.execute("SELECT 1 FROM case_context WHERE template_id='demo_joint_initial' LIMIT 1").fetchone():
                    db.execute("INSERT OR IGNORE INTO phase_templates VALUES (?,?,?,?,?,?)", (
                        "legacy_demo_joint_initial", old_joint["name"], old_joint["system_prompt"],
                        old_joint["instruction"], old_joint["version"], old_joint["updated_at"]))
                    db.execute("UPDATE case_context SET template_id='legacy_demo_joint_initial' WHERE template_id='demo_joint_initial'")
                db.execute("DELETE FROM phase_templates WHERE id='demo_joint_initial'")
        if visibility_changed:
            # Rebuild pages so deleted red-side JSON is not left in free pages.
            with self.connect() as db:
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                db.execute("VACUUM")

    @staticmethod
    def _snapshot(row):
        result = dict(row)
        result["situation"] = json.loads(result["situation"])
        return result

    def add_snapshot(self, data):
        if not isinstance(data, dict):
            raise ValidationError("态势快照必须是对象")
        situation = data.get("situation")
        if not isinstance(situation, dict) or not situation:
            raise ValidationError("态势内容必须是非空 JSON 对象")
        situation = sanitize_situation(situation)
        try:
            packed = json.dumps(situation, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError, RecursionError):
            raise ValidationError("态势内容必须是有效 JSON，不能包含非有限数字") from None
        if len(packed) > MAX_SNAPSHOT_CHARS:
            raise ValidationError("态势快照超过 1 MiB 字符，请先精简内容再保存")
        nested = situation.get("scenario")
        scenario = nested if isinstance(nested, dict) else {}
        scenario_name = data.get("scenario_name", scenario.get("name") or situation.get("ScenarioName") or "未命名想定")
        scenario_id = data.get("scenario_id", scenario.get("guid") or scenario.get("id") or situation.get("ScenarioGuid") or situation.get("ScenarioID") or "")
        scenario_name = text_field(scenario_name, "想定名称", 1000, True).strip()
        scenario_id = text_field(scenario_id, "想定 ID", 500).strip()
        current, inferred_time_source = _first_time(data, "scenario_time", [
            ("situation.scenario.current_time", scenario.get("current_time")),
            ("situation.scenario.scenario_time", scenario.get("scenario_time")),
            ("situation.CurrentTime", situation.get("CurrentTime")),
            ("situation.scenario_time", situation.get("scenario_time")),
            # The existing converted-state schema uses start_time for its current clock.
            ("situation.scenario.start_time", scenario.get("start_time")),
        ])
        if not current:
            raise ValidationError("态势中没有想定时间，请补录实际想定时间；采集时间不能代替想定时间")
        initial, _ = _first_time(data, "start_time", [
            ("situation.scenario.initial_time", scenario.get("initial_time")),
            ("situation.StartTime", situation.get("StartTime")),
            ("situation.ScenarioStartTime", situation.get("ScenarioStartTime")),
            ("situation.InitialTime", situation.get("InitialTime")),
        ])
        source = text_field(data.get("source", "manual"), "采集来源", 200, True)
        time_source = text_field(data.get("time_source") or inferred_time_source, "想定时间来源", 300)
        before = _timestamp(data.get("time_before"), "采集前想定时间")
        after = _timestamp(data.get("time_after"), "采集后想定时间")
        canonical = json.dumps({
            "scenario_name": scenario_name, "scenario_id": scenario_id,
            "scenario_time": current, "situation": situation,
        }, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        supplied_group = text_field(data.get("generalization_group", ""), "泛化分组", 200).strip()
        group = supplied_group or _default_group(scenario_name, scenario_id, digest)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT * FROM snapshots WHERE digest=?", (digest,)).fetchone()
            if previous is not None:
                if supplied_group and supplied_group != previous["generalization_group"]:
                    raise ValidationError("相同快照已属于其他泛化分组，不能重复保存到不同分组")
                return {"snapshot": self._snapshot(previous)}
            if scenario_id:
                known_groups = {row[0] for row in db.execute("SELECT DISTINCT generalization_group FROM snapshots WHERE scenario_id=?", (scenario_id,))}
            elif scenario_name != "未命名想定":
                known_groups = {row[0] for row in db.execute("SELECT DISTINCT generalization_group FROM snapshots WHERE scenario_id='' AND scenario_name=?", (scenario_name,))}
            else:
                known_groups = set()
            if len(known_groups) > 1:
                raise ValidationError("该想定已有不一致的泛化分组，请先核对已有数据")
            if known_groups:
                existing_group = next(iter(known_groups))
                if supplied_group and supplied_group != existing_group:
                    raise ValidationError("同一想定已有其他泛化分组，所有时刻和阶段必须使用同一分组")
                group = existing_group
            identifier = uid()
            db.execute("""INSERT INTO snapshots
                (id,scenario_name,scenario_id,scenario_time,start_time,elapsed_seconds,received_at,source,
                 time_source,time_before,time_after,situation,digest,generalization_group)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                identifier, scenario_name, scenario_id, current, initial, _elapsed_seconds(current, initial),
                now(), source, time_source, before, after, packed, digest, group,
            ))
            result = self._snapshot(self._find(db, "snapshots", identifier))
        return {"snapshot": result}

    def list_snapshots(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute("""SELECT id,scenario_name,scenario_id,scenario_time,
                start_time,elapsed_seconds,received_at,source,time_source,time_before,time_after,digest,generalization_group
                FROM snapshots ORDER BY received_at DESC,rowid DESC""")]

    def get_snapshot(self, identifier):
        with self.connect() as db:
            return {"snapshot": self._snapshot(self._find(db, "snapshots", identifier))}

    def _delete_candidate_dependencies(self, db, identifier):
        db.execute("DELETE FROM demo_trace_imports WHERE candidate_id=?", (identifier,))

    def _delete_case_dependencies(self, db, identifier):
        context = db.execute("SELECT snapshot_id FROM case_context WHERE case_id=?", (identifier,)).fetchone()
        db.execute("DELETE FROM demo_trace_imports WHERE case_id=?", (identifier,))
        db.execute("DELETE FROM case_context WHERE case_id=?", (identifier,))
        return {"snapshot_id": context["snapshot_id"] if context else None}

    def import_demo_trace_items(self, items):
        """Idempotently attach actual demo calls to cases with the same input."""
        if not isinstance(items, list) or len(items) > 500:
            raise ValidationError("演示日志单次最多导入 500 条记录")
        imported = new_cases = already_imported = duplicate_answers = 0
        case_ids = []
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for item in items:
                if (not isinstance(item, dict) or not isinstance(item.get("candidates"), list)
                        or len(item["candidates"]) != 1):
                    raise ValidationError("演示日志记录格式错误")
                candidate = item["candidates"][0]
                metadata = candidate.get("metadata") if isinstance(candidate, dict) else None
                session_id = metadata.get("session_id") if isinstance(metadata, dict) else None
                call_id = metadata.get("call_id") if isinstance(metadata, dict) else None
                if not isinstance(session_id, str) or not isinstance(call_id, str):
                    raise ValidationError("演示日志缺少调用标识")
                if db.execute("SELECT 1 FROM demo_trace_imports WHERE session_id=? AND call_id=?",
                              (session_id, call_id)).fetchone():
                    already_imported += 1
                    continue
                system = text_field(item.get("system_prompt", ""), "系统提示词", 40000)
                prompt = text_field(item.get("prompt", ""), "初始输入", required=True)
                digest = prompt_key(system, prompt)
                existing = db.execute("SELECT id FROM cases WHERE prompt_hash=? AND system_prompt=? AND prompt=? LIMIT 1",
                                      (digest, system, prompt)).fetchone()
                if existing:
                    case_id = existing["id"]
                else:
                    case_id = self._insert_case(db, item)
                    new_cases += 1
                answer = text_field(candidate.get("content", ""), "候选回答", required=True)
                duplicate = db.execute("SELECT id,content FROM candidates WHERE case_id=?", (case_id,)).fetchall()
                same = next((row for row in duplicate if normalized(row["content"]) == normalized(answer)), None)
                if same:
                    candidate_id = same["id"]
                    duplicate_answers += 1
                else:
                    candidate_id = self._insert_candidate(db, case_id, candidate)
                    imported += 1
                db.execute("INSERT INTO demo_trace_imports VALUES (?,?,?,?)",
                           (session_id, call_id, case_id, candidate_id))
                if case_id not in case_ids:
                    case_ids.append(case_id)
        return {"imported": imported, "new_cases": new_cases,
                "already_imported": already_imported,
                "duplicate_answers": duplicate_answers, "case_ids": case_ids}

    def list_templates(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute("""SELECT * FROM phase_templates
                WHERE id NOT IN ('demo_joint_initial','legacy_demo_joint_initial') ORDER BY rowid""")]

    def save_template(self, data):
        if not isinstance(data, dict):
            raise ValidationError("阶段模板必须是对象")
        identifier = data.get("id")
        if identifier is not None and (not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", identifier)):
            raise ValidationError("无效模板编号")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = dict(self._find(db, "phase_templates", identifier)) if identifier else {}
            name = text_field(data.get("name", existing.get("name", "")), "阶段名称", 100, True).strip()
            system = text_field(data.get("system_prompt", existing.get("system_prompt", DEFAULT_SYSTEM)), "系统提示词", 40000)
            instruction = text_field(data.get("instruction", existing.get("instruction", DEFAULT_INSTRUCTION)), "阶段任务要求", 40000, True)
            version = existing.get("version", 0) + 1
            identifier = identifier or uid()
            db.execute("""INSERT INTO phase_templates VALUES (?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                name=excluded.name,system_prompt=excluded.system_prompt,instruction=excluded.instruction,
                version=excluded.version,updated_at=excluded.updated_at""", (identifier, name, system, instruction, version, now()))
            result = dict(self._find(db, "phase_templates", identifier))
        return {"template": result}

    def create_case(self, data):
        if not isinstance(data, dict) or "snapshot_id" not in data:
            return super().create_case(data)
        snapshot_id, template_id = data.get("snapshot_id"), data.get("template_id")
        if not isinstance(snapshot_id, str) or not snapshot_id:
            raise ValidationError("请选择有效态势快照")
        if not isinstance(template_id, str) or not template_id:
            raise ValidationError("请选择阶段模板")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            snapshot = self._snapshot(self._find(db, "snapshots", snapshot_id))
            template = dict(self._find(db, "phase_templates", template_id))
            system = text_field(data.get("system_prompt", template["system_prompt"]), "系统提示词", 40000)
            instruction = text_field(data.get("instruction", template["instruction"]), "本次任务要求", 40000, True)
            situation = json.dumps(snapshot["situation"], ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
            prompt = (f"想定名称：{snapshot['scenario_name']}\n想定 ID：{snapshot['scenario_id'] or '未提供'}\n"
                      f"想定时间：{snapshot['scenario_time']}\n阶段：{template['name']}\n\n"
                      f"本次任务要求：\n{instruction}\n\n原始游戏态势（JSON）：\n{situation}")
            if len(prompt) > MAX_PROMPT_CHARS:
                raise ValidationError("态势快照与任务要求生成的输入超过 200000 字，请精简态势后重新保存快照；内容不会自动截断")
            title = data.get("title") or f"{snapshot['scenario_name']} · {snapshot['scenario_time']} · {template['name']}"[:160]
            case_id = self._insert_case(db, {"title": title, "prompt": prompt, "system_prompt": system, "tags": data.get("tags", [])})
            db.execute("INSERT INTO case_context VALUES (?,?,?,?,?,?,?)", (
                case_id, snapshot_id, template_id, template["version"], template["name"], instruction, _group_hash(snapshot["generalization_group"]),
            ))
            self._audit(db, case_id, "scenario_context_frozen", {
                "snapshot_id": snapshot_id, "template_id": template_id, "template_version": template["version"],
                "phase_name": template["name"], "scenario_time": snapshot["scenario_time"],
                "generalization_group": snapshot["generalization_group"],
            })
        return self.get_case(case_id)

    def create_analysis_case(self, snapshot_id, data=None):
        """Freeze a blue-visible analysis prompt as its own DPO review case."""
        if not isinstance(snapshot_id, str) or not snapshot_id:
            raise ValidationError("请选择有效态势快照")
        if data is None:
            data = {}
        if not isinstance(data, dict) or set(data) - {"instruction", "title", "tags"}:
            raise ValidationError("态势分析只接受 instruction、title 和 tags")
        extra_tags = data.get("tags", [])
        if not isinstance(extra_tags, list):
            raise ValidationError("标签必须是数组")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            snapshot = self._snapshot(self._find(db, "snapshots", snapshot_id))
            template = dict(self._find(db, "phase_templates", "situation_analysis_initial"))
            instruction = data.get("instruction", ANALYSIS_INSTRUCTION)
            prompt = build_analysis_prompt(snapshot, instruction)
            # The independent analysis agent has a fixed text contract. A
            # previously customized template must not silently force JSON on
            # new cases; only its phase identity/version is retained here.
            system = ANALYSIS_SYSTEM
            digest = prompt_key(system, prompt)
            previous_rows = db.execute("""SELECT c.id,c.tags FROM cases c JOIN case_context x ON x.case_id=c.id
                WHERE c.prompt_hash=? AND c.system_prompt=? AND c.prompt=?
                    AND x.snapshot_id=? AND x.template_id='situation_analysis_initial'""",
                (digest, system, prompt, snapshot_id)).fetchall()
            previous = next((row for row in previous_rows
                             if "输出格式:纯文本" in json.loads(row["tags"])), None)
            if previous:
                case_id = previous["id"]
            else:
                default_title = f"{snapshot['scenario_name']} · {snapshot['scenario_time']} · 态势分析"[:160]
                title = data.get("title") or default_title
                tags = ["角色:situation_analysis", "输出格式:纯文本",
                        f"游戏时间:{snapshot['scenario_time']}"[:60], *extra_tags]
                case_id = self._insert_case(db, {"title": title, "prompt": prompt,
                    "system_prompt": system, "tags": tags})
                db.execute("INSERT INTO case_context VALUES (?,?,?,?,?,?,?)", (
                    case_id, snapshot_id, template["id"], template["version"], template["name"],
                    instruction, _group_hash(snapshot["generalization_group"]),
                ))
                self._audit(db, case_id, "situation_analysis_context_frozen", {
                    "snapshot_id": snapshot_id, "template_id": template["id"],
                    "template_version": template["version"],
                    "scenario_time": snapshot["scenario_time"],
                })
        return self.get_case(case_id)

    def create_demo_joint_case(self, snapshot_id, template_id, instruction,
                               system_prompt, prompt, title="", tags=None):
        """Freeze the demo planner's actual joint model messages with a snapshot."""
        system = text_field(system_prompt, "联合指挥系统提示词", 40000, True)
        user = text_field(prompt, "联合指挥 JSON 输入", MAX_PROMPT_CHARS, True)
        requirement = text_field(instruction, "本次任务要求", 40000, True)
        if not isinstance(snapshot_id, str) or not isinstance(template_id, str):
            raise ValidationError("请选择态势快照和阶段模板")
        if tags is None:
            tags = []
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            snapshot = self._snapshot(self._find(db, "snapshots", snapshot_id))
            template = dict(self._find(db, "phase_templates", template_id))
            name = title or f"{snapshot['scenario_name']} · {snapshot['scenario_time']} · 联合指挥"
            digest = prompt_key(system, user)
            previous = db.execute("""SELECT c.id FROM cases c JOIN case_context x ON x.case_id=c.id
                WHERE c.prompt_hash=? AND c.system_prompt=? AND c.prompt=? AND x.snapshot_id=? LIMIT 1""",
                (digest, system, user, snapshot_id)).fetchone()
            if previous:
                case_id = previous["id"]
            else:
                case_id = self._insert_case(db, {"title": name[:160], "prompt": user,
                    "system_prompt": system, "tags": ["角色:joint", "演示协议", *tags]})
                db.execute("INSERT INTO case_context VALUES (?,?,?,?,?,?,?)", (
                    case_id, snapshot_id, template_id, template["version"], template["name"],
                    requirement, _group_hash(snapshot["generalization_group"]),
                ))
                self._audit(db, case_id, "demo_joint_context_frozen", {
                    "snapshot_id": snapshot_id, "template_id": template_id,
                    "template_version": template["version"],
                    "scenario_time": snapshot["scenario_time"],
                })
        return self.get_case(case_id)

    @staticmethod
    def _contexts(db, case_id=None):
        sql = """SELECT c.*,s.scenario_name,s.scenario_id,s.scenario_time,s.start_time,s.elapsed_seconds,
            s.received_at,s.source,s.time_source,s.time_before,s.time_after,s.digest,s.generalization_group
            FROM case_context c JOIN snapshots s ON s.id=c.snapshot_id"""
        rows = db.execute(sql + " WHERE c.case_id=?", (case_id,)) if case_id is not None else db.execute(sql)
        return {row["case_id"]: dict(row) for row in rows}

    def get_case(self, identifier):
        result = super().get_case(identifier)
        with self.connect() as db:
            result["context"] = self._contexts(db, identifier).get(identifier)
        if result["context"] and result["context"]["template_id"] == "situation_analysis_initial":
            result["context"]["analysis_output_format"] = (
                "text" if "输出格式:纯文本" in result["case"]["tags"] else "json")
        return result

    def list_cases(self, search="", status="all"):
        rows = super().list_cases(search, status)
        with self.connect() as db:
            contexts = self._contexts(db)
        for row in rows:
            context = contexts.get(row["id"])
            if context and context["template_id"] == "situation_analysis_initial":
                context["analysis_output_format"] = (
                    "text" if "输出格式:纯文本" in row["tags"] else "json")
            row["context"] = None if context is None else {key: context[key] for key in (
                "snapshot_id", "scenario_name", "scenario_id", "scenario_time", "received_at", "phase_name",
                "template_id", "template_version", "start_time", "elapsed_seconds", "source", "time_source", "generalization_group",
                "analysis_output_format",
            ) if key in context}
        return rows

    def _paired_rows(self):
        rows = super()._paired_rows()
        with self.connect() as db:
            contexts = self._contexts(db)
        for row in rows:
            row["context"] = contexts.get(row["case_id"])
            if row["context"]:
                row["split_hash"] = row["context"]["split_hash"]
        return rows

    def get_middleware_config(self):
        with self.connect() as db:
            row = db.execute("SELECT value FROM settings WHERE key='middleware'").fetchone()
        return dict(DEFAULT_MIDDLEWARE) if row is None else json.loads(row["value"])

    def save_middleware_config(self, data):
        from .middleware import validate_config

        if not isinstance(data, dict):
            raise ValidationError("中间件配置必须是对象")
        config = validate_config({**self.get_middleware_config(), **data})
        with self.connect() as db:
            db.execute("INSERT INTO settings VALUES ('middleware',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       (json.dumps(config, ensure_ascii=False, allow_nan=False),))
        return config
