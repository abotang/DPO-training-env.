"""Independent game situation analysis over blue-visible snapshot facts.

The prompt deliberately contains only a small projection of friendly units and
observed contacts. Analysis output is a proposal for human review, never a
simulator command or an applied area. No provider is called in this module.
"""

from __future__ import annotations

import json
import math

from .visibility import sanitize_situation, VisibilityError


LEGACY_ANALYSIS_INSTRUCTION = "拿到态势数据分析态势，明确已方防御重心，敌方进攻轴线，整个战场态势的核心制空区在哪里"
LEGACY_ANALYSIS_SYSTEM = (
    "你是游戏态势分析智能体。仅依据输入中的蓝方单元和蓝方已探测接触分析当前游戏局面，"
    "不要使用或推测未探测红方单位、固定想定坐标、历史战果；不要分配任务或调用游戏接口。"
    "将当前坐标只用于本次地图定位，重点说明相对位置、分布和证据。"
    "严格只返回一个 JSON 对象，不加 Markdown。顶层字段必须恰为 overall_situation、"
    "own_defense_focus、enemy_attack_axis、core_airspace。"
    "overall_situation 为 {assessment,evidence,uncertainty}；"
    "own_defense_focus 为 {assessment,center,radius_km,evidence,uncertainty}；"
    "enemy_attack_axis 为 {assessment,start,end,evidence,uncertainty}；"
    "core_airspace 为 null 或 {center,radius_km,basis,evidence,uncertainty}。"
    "center/start/end 是 {lat,lon} 或 null；没有足够证据时用 null，不能编造坐标。"
    "每个 evidence 是 {source,guid,fact}，source 只可为 friendly_unit、observed_contact、"
    "scenario_time；前两者的 guid 必须来自输入相应清单，scenario_time 的 guid 为 null。"
    "assessment、basis、fact、uncertainty 用简短文本；每部分 uncertainty 必须说明不确定性，"
    "即使没有明显不确定性也应说明当前可见范围的限制。"
)
ANALYSIS_INSTRUCTION = """请依据当前游戏仿真态势，完成一轮可复核的态势研判。先核对想定时间、己方蓝方单元的位置与分布，以及蓝方本轮已经探测到的红方接触。只有当前输入是已知事实；未探测目标、身份不明接触的真实身份、历史方案和任务下发记录都不能当作当前敌情或战果。

【整体态势】
概括己方部署、已知威胁与可能接触方向的相对关系。区分直接观测到的事实与基于事实作出的推测；不要把单个静态位置写成已经确认的行动趋势。

【己方防御重心】
结合己方单元的分布、关键平台与需要保持覆盖的方向，指出当前防御重心及依据。不要只按固定坐标或单一目标名称判断。如现有位置证据足够，在独立行写“中心：北纬×度，东经×度”和“半径：×千米”；否则写“中心：无法定位”“半径：无法确定”。

【敌方可能进攻轴线】
依据已探测接触的位置、类型及输入中确有的活动信息，说明可能来向、指向和与己方防御重心的关系。单个静态快照不能证明真实航向或攻击意图；证据不足时明确写“目前不能确定”，指出需要继续观察什么。如足以定位，在独立行写“起点：北纬×度，东经×度”和“终点：北纬×度，东经×度”；否则写“起点：无法定位”和“终点：无法定位”。

【核心制空区】
根据己方防御重心、已知威胁方向和双方相对位置，指出当前最值得关注的交锋空域及选择理由。该区域是随态势变化的本轮建议，不照搬历史区域、固定经纬度或固定半径。如位置证据足够，在独立行写“中心：北纬×度，东经×度”和“半径：×千米”；否则写“中心：无法定位”“半径：无法确定”。

每一部分用简短中文写结论、可核查依据和主要不确定性；引用输入中的实际单元名称或接触编号。建议坐标必须由本轮已知位置支撑，推定中心需说明由哪些位置关系得到，不编造精度或未经核算的距离。上述坐标行只示意格式：把“×”替换成有依据的十进制度数值，并按实际坐标选择“北纬”或“南纬”、“东经”或“西经”，不可照抄占位符。只输出上述中文文本，不输出 JSON、代码块、英文键名、任务分配、行动命令或冗长推理过程。"""
ANALYSIS_SYSTEM = (
    "你是游戏仿真态势分析智能体。输入仅包含蓝方单元、蓝方已探测的红方接触和想定时间。"
    "只根据当前输入区分观测事实、可能判断与未知信息；不补造未探测单位、接触身份、行动趋势或历史战果。"
    "当前经纬度只用于本轮临时定位，重点研判相对部署关系；不能照搬固定点位。"
    "严格按本次分析要求中的四个中文标题输出自然语言文本，坐标和半径只在证据足够时按指定中文行格式给出。"
    "不输出 JSON、英文键名、任务分配、具体行动命令或冗长推理过程。"
)
MAX_ANALYSIS_PROMPT = 200000
MAX_RECORDS = 1000


class AnalysisError(ValueError):
    """A bounded, content-free validation error."""


def _guid(value):
    return value.strip().strip("{}").casefold() if isinstance(value, str) else ""


def _number(value, low, high):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and low <= number <= high else None


def _first_number(row, keys, low, high):
    for key in keys:
        if key in row:
            value = _number(row[key], low, high)
            if value is not None:
                return value
    return None


def _point(row):
    if not isinstance(row, dict):
        return None
    lat = _first_number(row, ("lat", "Latitude", "latitude"), -90, 90)
    lon = _first_number(row, ("lon", "Longitude", "longitude"), -180, 180)
    return {"lat": lat, "lon": lon} if lat is not None and lon is not None else None


def _rows(source):
    stack = list(reversed(source)) if isinstance(source, list) else []
    seen = 0
    while stack:
        row = stack.pop()
        seen += 1
        if seen > MAX_RECORDS * 4:
            raise AnalysisError("态势单元层级过大，请先精简快照")
        if not isinstance(row, dict):
            continue
        yield row
        children = row.get("children")
        if isinstance(children, list):
            stack.extend(reversed(children))


def _record(row, group):
    identifier = row.get("guid") or row.get("id")
    if not isinstance(identifier, str) or not identifier.strip():
        return None
    name = row.get("name")
    unit_type = row.get("unit_type") or row.get("UnitType")
    record = {"guid": identifier[:200],
              "name": name[:200] if isinstance(name, str) else "",
              "unit_type": unit_type[:80] if isinstance(unit_type, str) else "",
              "group": group[:60]}
    position = _point(row)
    if position:
        record.update(position)
    for key, output_key, low, high in (
        ("speed", "speed", 0, 100000), ("CurrentSpeed", "speed", 0, 100000),
        ("damage", "damage", 0, 100), ("Damage", "damage", 0, 100),
        ("fuel", "fuel", 0, 100), ("FuelRec", "fuel", 0, 100),
    ):
        if output_key not in record and key in row:
            number = _number(row[key], low, high)
            if number is not None:
                record[output_key] = number
    for key in ("airborne", "in_facility", "AirCraftInFacility"):
        if isinstance(row.get(key), bool):
            record[key] = row[key]
    return record


def _collect(groups, *, friendly=False):
    result = []
    seen = set()
    for group, rows in groups:
        for row in _rows(rows):
            if friendly and (row.get("IsEnemy") is True or row.get("isEnemy") is True or
                             "红" in str(row.get("SideName") or row.get("sideName") or "")):
                raise AnalysisError("快照中的己方单元含敌方标记，不能用于态势分析")
            record = _record(row, group)
            if record is None:
                continue
            identifier = _guid(record["guid"])
            if identifier in seen:
                continue
            seen.add(identifier)
            result.append(record)
            if len(result) > MAX_RECORDS:
                raise AnalysisError("态势实体过多，请先精简快照")
    return result


def _blue_side(side):
    if not isinstance(side, dict):
        return False
    color = str(side.get("color") or side.get("SideColor") or "").strip().casefold()
    name = str(side.get("name") or "")
    if color == "#ff0000" or "红" in name:
        return False
    return color == "#0000ff" or (not color and ("蓝" in name or name.casefold() in {"blue", "blue side"}))


def project_analysis_situation(snapshot: dict) -> dict:
    """Keep only proven blue own units and observed contacts from a saved snapshot."""
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("situation"), dict):
        raise AnalysisError("请选择有效的态势快照")
    try:
        visible = sanitize_situation(snapshot["situation"])
    except VisibilityError:
        raise AnalysisError("快照无法确认蓝方可见范围，不能用于态势分析") from None
    side = visible.get("side")
    if isinstance(side, list):
        if len(side) != 1 or not _blue_side(side[0]):
            raise AnalysisError("快照无法确认蓝方可见范围，不能用于态势分析")
        blue = side[0]
        unit_groups = [("own", blue.get("activeUnits"))]
        for tree in visible.get("FightTree", []):
            if isinstance(tree, dict):
                unit_groups.append(("own", tree.get("FightTree")))
        contact_groups = [("observed", blue.get("contacts"))]
    elif isinstance(side, dict) and _blue_side(side):
        units = visible.get("units")
        contacts = visible.get("contacts")
        if not isinstance(units, dict) or not isinstance(contacts, dict):
            raise AnalysisError("快照缺少蓝方单元或已探测接触")
        unit_groups = list(units.items())
        contact_groups = list(contacts.items())
    else:
        raise AnalysisError("快照无法确认蓝方可见范围，不能用于态势分析")
    friendly = _collect(unit_groups, friendly=True)
    observed = _collect(contact_groups)
    return {"visibility_scope": "blue_observed_only",
            "scenario": {"name": str(snapshot.get("scenario_name") or "")[:200],
                         "time": str(snapshot.get("scenario_time") or "")[:200]},
            "friendly_units": friendly, "observed_contacts": observed}


def build_analysis_prompt(snapshot: dict, instruction: str = ANALYSIS_INSTRUCTION) -> str:
    if not isinstance(instruction, str) or not instruction.strip() or len(instruction) > 40000:
        raise AnalysisError("态势分析要求不能为空且不能超过 40000 字")
    payload = {"instruction": instruction, "situation": project_analysis_situation(snapshot)}
    try:
        prompt = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        raise AnalysisError("态势快照无法编码为 JSON") from None
    if len(prompt) > MAX_ANALYSIS_PROMPT:
        raise AnalysisError("态势分析输入超过 200000 字，请先精简快照")
    return prompt


def _strict_float(raw):
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("nonfinite")
    return value


def _parse_json(raw):
    if not isinstance(raw, str) or len(raw) > 200000:
        raise AnalysisError("态势分析结果不是有效 JSON 对象")
    try:
        value = json.loads(raw, parse_float=_strict_float,
                           parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()))
    except (ValueError, RecursionError):
        raise AnalysisError("态势分析结果不是有效 JSON 对象") from None
    if not isinstance(value, dict):
        raise AnalysisError("态势分析结果顶层必须是 JSON 对象")
    return value


def _check_text(value, field):
    if not isinstance(value, str) or not value.strip() or len(value) > 2000:
        raise AnalysisError(f"态势分析结果的 {field} 字段无效")


def _check_point(value, field, nullable=False):
    if value is None and nullable:
        return
    if (not isinstance(value, dict) or set(value) != {"lat", "lon"}
            or _number(value.get("lat"), -90, 90) is None
            or _number(value.get("lon"), -180, 180) is None):
        raise AnalysisError(f"态势分析结果的 {field} 坐标无效")


def _check_evidence(value, field, friendly_ids, contact_ids):
    if not isinstance(value, list) or len(value) > 30:
        raise AnalysisError(f"态势分析结果的 {field}.evidence 无效")
    for item in value:
        if not isinstance(item, dict) or set(item) != {"source", "guid", "fact"}:
            raise AnalysisError(f"态势分析结果的 {field}.evidence 无效")
        source = item["source"]
        _check_text(item["fact"], f"{field}.evidence.fact")
        identifier = item["guid"]
        if source == "scenario_time":
            if identifier is not None:
                raise AnalysisError(f"态势分析结果的 {field}.evidence 引用无效")
        elif source in {"friendly_unit", "observed_contact"}:
            pool = friendly_ids if source == "friendly_unit" else contact_ids
            if not isinstance(identifier, str) or _guid(identifier) not in pool:
                raise AnalysisError(f"态势分析结果的 {field}.evidence 引用无效")
        else:
            raise AnalysisError(f"态势分析结果的 {field}.evidence 来源无效")


def validate_analysis_json(content: str, prompt: str) -> dict:
    """Require exact schema and evidence GUIDs visible in the frozen prompt."""
    decision = _parse_json(content)
    if set(decision) != {"overall_situation", "own_defense_focus", "enemy_attack_axis", "core_airspace"}:
        raise AnalysisError("态势分析结果缺少规定的四个部分")
    try:
        source = json.loads(prompt)
        situation = source["situation"]
        if situation["visibility_scope"] != "blue_observed_only":
            raise KeyError("visibility_scope")
        friendly_ids = {_guid(item["guid"]) for item in situation["friendly_units"]}
        contact_ids = {_guid(item["guid"]) for item in situation["observed_contacts"]}
    except (TypeError, ValueError, KeyError, RecursionError):
        raise AnalysisError("态势分析输入缺少蓝方可见范围标记") from None
    schema = {
        "overall_situation": {"assessment", "evidence", "uncertainty"},
        "own_defense_focus": {"assessment", "center", "radius_km", "evidence", "uncertainty"},
        "enemy_attack_axis": {"assessment", "start", "end", "evidence", "uncertainty"},
    }
    for key, required in schema.items():
        section = decision[key]
        if not isinstance(section, dict) or set(section) != required:
            raise AnalysisError(f"态势分析结果的 {key} 结构无效")
        _check_text(section["assessment"], f"{key}.assessment")
        _check_text(section["uncertainty"], f"{key}.uncertainty")
        _check_evidence(section["evidence"], key, friendly_ids, contact_ids)
    focus = decision["own_defense_focus"]
    _check_point(focus["center"], "own_defense_focus.center", nullable=True)
    radius = focus["radius_km"]
    if radius is not None and (_number(radius, 0.001, 10000) is None or focus["center"] is None):
        raise AnalysisError("态势分析结果的 own_defense_focus.radius_km 无效")
    axis = decision["enemy_attack_axis"]
    _check_point(axis["start"], "enemy_attack_axis.start", nullable=True)
    _check_point(axis["end"], "enemy_attack_axis.end", nullable=True)
    if (axis["start"] is None) != (axis["end"] is None):
        raise AnalysisError("态势分析结果的进攻轴线需要两个端点或均为空")
    core = decision["core_airspace"]
    if core is not None:
        if not isinstance(core, dict) or set(core) != {"center", "radius_km", "basis", "evidence", "uncertainty"}:
            raise AnalysisError("态势分析结果的 core_airspace 结构无效")
        _check_point(core["center"], "core_airspace.center")
        if _number(core["radius_km"], 0.001, 10000) is None:
            raise AnalysisError("态势分析结果的 core_airspace.radius_km 无效")
        _check_text(core["basis"], "core_airspace.basis")
        _check_text(core["uncertainty"], "core_airspace.uncertainty")
        _check_evidence(core["evidence"], "core_airspace", friendly_ids, contact_ids)
    return decision


__all__ = ["ANALYSIS_INSTRUCTION", "ANALYSIS_SYSTEM",
           "LEGACY_ANALYSIS_INSTRUCTION", "LEGACY_ANALYSIS_SYSTEM", "AnalysisError",
           "project_analysis_situation", "build_analysis_prompt", "validate_analysis_json"]
