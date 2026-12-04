"""Turn a candidate JSON answer and its saved situation into read-only map data.

This module deliberately uses only coordinates present in the candidate or the
snapshot. A rule-based area pattern is described, never guessed or drawn as an
already computed polygon. No simulator client or execution code is imported.
"""

from __future__ import annotations

import json
import math
import re


MAX_RESPONSE_BYTES = 256 * 1024
MAX_MARKERS = 500
MAX_SHAPES = 50
MAX_AREA_POINTS = 100
MAX_CALLS = 100
MAX_WARNINGS = 40


def _number(value, minimum, maximum):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and minimum <= number <= maximum else None


def _json_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("non-finite JSON number")
    return number


def _first_number(row, keys, minimum, maximum):
    for key in keys:
        if key in row:
            number = _number(row[key], minimum, maximum)
            if number is not None:
                return number
    return None


def _position(row):
    if not isinstance(row, dict):
        return None
    lat = _first_number(row, ("lat", "Latitude", "latitude"), -90, 90)
    lon = _first_number(row, ("lon", "Longitude", "longitude"), -180, 180)
    return {"lat": lat, "lon": lon} if lat is not None and lon is not None else None


def _guid(value):
    return value.strip().strip("{}").casefold() if isinstance(value, str) else ""


def _label(value, fallback="", limit=160):
    return value[:limit] if isinstance(value, str) and value.strip() else fallback


def _rows(value):
    """Iterate nested unit groups without trusting their depth or contents."""
    stack = list(reversed(value)) if isinstance(value, list) else []
    visited = 0
    while stack and visited < 5000:
        row = stack.pop()
        visited += 1
        if not isinstance(row, dict):
            continue
        yield row
        children = row.get("children")
        if isinstance(children, list):
            stack.extend(reversed(children[:2000]))


def _parse(content):
    if not isinstance(content, str):
        return None, "候选回答不是文本。"
    if len(content.encode("utf-8", errors="replace")) > MAX_RESPONSE_BYTES:
        return None, "候选回答超过 256 KiB，地图预览已跳过。"
    value = content.strip()
    if value.startswith("```") and value.endswith("```"):
        first_newline = value.find("\n")
        if first_newline > 0 and value[3:first_newline].strip().lower() in ("", "json"):
            value = value[first_newline + 1:-3].strip()
    try:
        parsed = json.loads(value, parse_float=_json_float,
                            parse_constant=lambda _constant: (_ for _ in ()).throw(ValueError("non-finite")))
    except (ValueError, RecursionError):
        return None, "候选回答不是有效的 JSON 对象；请查看原文后再评价。"
    if not isinstance(parsed, dict):
        return None, "候选回答的顶层必须是 JSON 对象。"
    return parsed, ""


def _context(situation):
    markers = []
    units = {}
    contacts = {}
    seen = set()

    def add(row, side):
        if not isinstance(row, dict):
            return
        guid = _guid(row.get("guid") or row.get("id"))
        if not guid:
            return
        name = _label(row.get("name"), guid[:12])
        location = _position(row)
        record = {"guid": str(row.get("guid") or row.get("id")), "name": name,
                  "kind": _label(row.get("unit_type") or row.get("UnitType"), "unknown", 80),
                  "lat": location["lat"] if location else None,
                  "lon": location["lon"] if location else None}
        index = units if side == "friendly" else contacts
        index.setdefault(guid, record)
        if not location or len(markers) >= MAX_MARKERS or (side, guid) in seen:
            return
        seen.add((side, guid))
        markers.append({"id": record["guid"], "name": name, "kind": record["kind"],
                        "lat": location["lat"], "lon": location["lon"], "side": side,
                        "selected": False, "role": "context"})

    if not isinstance(situation, dict):
        return markers, units, contacts
    sides = situation.get("side")
    if isinstance(sides, list):
        # Some WS frames have mojibake side names while their side colors are
        # intact. Prefer the explicit blue color, then use a readable name.
        blue = next((row for row in sides if isinstance(row, dict)
                     and str(row.get("color") or "").strip().casefold() == "#0000ff"), None)
        if blue is None:
            blue = next((row for row in sides if isinstance(row, dict)
                         and "蓝" in str(row.get("name") or "")), None)
        if blue:
            for row in _rows(blue.get("activeUnits")):
                add(row, "friendly")
            blue_id = _guid(blue.get("id"))
            for group in situation.get("FightTree", []) if isinstance(situation.get("FightTree"), list) else []:
                if isinstance(group, dict) and blue_id and _guid(group.get("SideID")) == blue_id:
                    for row in _rows(group.get("FightTree")):
                        add(row, "friendly")
            blue_ids = set(units)
            for row in _rows(blue.get("contacts")):
                # Raw frames contain side inventories for both camps. Blue's
                # contact list may also contain friendly or unknown tracks.
                # Draw only tracks explicitly reported as red and not resolved
                # to a blue active unit. Never walk red.activeUnits.
                actual = _guid(row.get("actualUnitId") or row.get("ActualUnitID")
                               or row.get("actualUnitGuid"))
                color = str(row.get("SideColor") or row.get("color") or "").strip().casefold()
                marked_red = color == "#ff0000" or (not color and (
                    row.get("IsEnemy") is True or row.get("isEnemy") is True or
                    "红" in str(row.get("SideName") or row.get("sideName") or "")))
                if marked_red and actual not in blue_ids:
                    add(row, "contact")
    else:
        for rows in (situation.get("units") or {}).values() if isinstance(situation.get("units"), dict) else []:
            for row in _rows(rows):
                add(row, "friendly")
        for rows in (situation.get("contacts") or {}).values() if isinstance(situation.get("contacts"), dict) else []:
            for row in _rows(rows):
                add(row, "contact")
    return markers, units, contacts


def _points(value):
    if not isinstance(value, list) or not 3 <= len(value) <= MAX_AREA_POINTS:
        return None
    result = [_position(row) for row in value]
    return result if all(point is not None for point in result) else None


def _shape_area(area, name, identifier, shapes, warn):
    if not isinstance(area, dict):
        return "missing", "未给出区域", ""
    pattern = _label(area.get("pattern"), "", 100)
    points = _points(area.get("points")) if "points" in area else None
    if points:
        if len(shapes) < MAX_SHAPES:
            shapes.append({"id": identifier, "name": name, "kind": "polygon", "points": points, "style": "proposed"})
        return "explicit", f"明确给出 {len(points)} 个顶点", ""
    if "points" in area:
        warn(f"{name} 的区域顶点无效或超过 {MAX_AREA_POINTS} 个，未绘制。")
    center = _position(area)
    radius = _number(area.get("radius_km"), 0.001, 10000)
    if center and radius is not None:
        if len(shapes) < MAX_SHAPES:
            shapes.append({"id": identifier, "name": name, "kind": "circle", "center": center,
                           "radius_km": radius, "style": "proposed"})
        return "explicit", f"圆形区域，半径 {radius:g} km", ""
    if pattern:
        return "pattern", f"规则模式 {pattern}；尚未计算实际顶点", pattern
    existing = _label(area.get("existing_area_guid"))
    if existing:
        return "pattern", f"复用既有区域 {existing}；需核对当前区域位置", "existing_area_guid"
    return "missing", "未找到可绘制的区域坐标", ""


_TEXT_HEADINGS = {
    "【整体态势】": "overall",
    "【己方防御重心】": "defense",
    "【敌方可能进攻轴线】": "axis",
    "【核心制空区】": "core",
}
_TEXT_POSITION = re.compile(
    r"^(北纬|南纬)\s*(\d{1,2}(?:\.\d+)?)\s*(?:度|°)\s*[,，]\s*"
    r"(东经|西经)\s*(\d{1,3}(?:\.\d+)?)\s*(?:度|°)$"
)
_TEXT_RADIUS = re.compile(r"^(\d+(?:\.\d+)?)\s*千米$")
_TEXT_INLINE_CORE_CENTER = re.compile(
    r"(?:推荐|建议|拟定|候选)?\s*"
    r"(?:核心制空区|制空区|空域)?\s*中心\s*[:：]\s*"
    r"(?:纬度|纬)\s*([+-]?\d+(?:\.\d+)?)\s*[、,，]\s*"
    r"(?:经度|经)\s*([+-]?\d+(?:\.\d+)?)"
)
_TEXT_INLINE_CORE_RADIUS = re.compile(
    r"(?:参考\s*)?(?:作用\s*)?半径\s*[:：]\s*"
    r"([+-]?\d+(?:\.\d+)?)\s*(?:千米|公里|km|KM)"
)


def _text_sections(content):
    sections = {key: [] for key in _TEXT_HEADINGS.values()}
    current = None
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if line in _TEXT_HEADINGS:
            current = _TEXT_HEADINGS[line]
        elif current and line:
            sections[current].append(line[:1000])
    return sections


def _text_field(lines, key):
    values = [line.split("：", 1)[1].strip() for line in lines
              if line.startswith(key + "：")]
    return values[0] if len(values) == 1 else None


def _text_position(value):
    match = _TEXT_POSITION.fullmatch(value or "")
    if not match:
        return None
    lat = _number(match.group(2), 0, 90)
    lon = _number(match.group(4), 0, 180)
    if lat is None or lon is None:
        return None
    return {"lat": -lat if match.group(1) == "南纬" else lat,
            "lon": -lon if match.group(3) == "西经" else lon}


def _text_radius(value):
    match = _TEXT_RADIUS.fullmatch(value or "")
    return _number(match.group(1), 0.001, 10000) if match else None


def _text_inline_core_airspace(content):
    """Parse one explicit inline core-airspace recommendation.

    This is deliberately label-bound: prose numbers are never treated as map
    coordinates unless the same line labels both latitude/longitude and the
    radius of the recommended airspace.
    """
    for raw_line in content.splitlines():
        line = raw_line.strip()
        center_match = _TEXT_INLINE_CORE_CENTER.search(line)
        if not center_match:
            continue
        radius_match = _TEXT_INLINE_CORE_RADIUS.search(line)
        if not radius_match:
            continue
        lat = _number(center_match.group(1), -90, 90)
        lon = _number(center_match.group(2), -180, 180)
        radius = _number(radius_match.group(1), 0.001, 10000)
        if lat is None or lon is None or radius is None:
            continue
        return {"center": {"lat": lat, "lon": lon}, "radius_km": radius}
    return None


def build_analysis_text_map(candidate_content: str, situation: dict) -> dict:
    """Preview only explicitly labeled Chinese coordinates in a text analysis."""
    markers, _units, _contacts = _context(situation)
    result = {"analysis_output_format": "text", "valid_json": False, "error": "",
              "decision": {}, "analysis": {}, "markers": markers, "shapes": [],
              "assignments": [], "warnings": []}
    if not isinstance(candidate_content, str) or len(candidate_content.encode("utf-8", errors="replace")) > MAX_RESPONSE_BYTES:
        result["warnings"].append("回答过长或不是文本，未解析候选区域。")
        return result
    sections = _text_sections(candidate_content)
    defense = sections["defense"]
    focus = _text_position(_text_field(defense, "中心"))
    focus_radius = _text_radius(_text_field(defense, "半径"))
    if focus and focus_radius is not None:
        result["shapes"].append({"id": "defense_focus", "name": "己方防御重心",
            "kind": "circle", "center": focus, "radius_km": focus_radius,
            "style": "proposed", "category": "defense_focus"})
    elif focus and len(markers) < MAX_MARKERS:
        markers.append({"id": "defense_focus", "name": "己方防御重心", "kind": "analysis",
                        "lat": focus["lat"], "lon": focus["lon"], "side": "analysis",
                        "selected": True, "role": "defense_focus", "category": "defense_focus"})
    axis = sections["axis"]
    start = _text_position(_text_field(axis, "起点"))
    end = _text_position(_text_field(axis, "终点"))
    if start and end:
        result["shapes"].append({"id": "enemy_axis", "name": "敌方可能进攻轴线",
            "kind": "line", "points": [start, end], "style": "axis", "category": "attack_axis"})
    elif start or end:
        result["warnings"].append("敌方可能进攻轴线只有一个有效端点，未绘制。")
    core = sections["core"]
    center = _text_position(_text_field(core, "中心"))
    radius = _text_radius(_text_field(core, "半径"))
    if not (center and radius is not None):
        inline_core = _text_inline_core_airspace(candidate_content)
        if inline_core:
            center = inline_core["center"]
            radius = inline_core["radius_km"]
    if center and radius is not None:
        result["shapes"].append({"id": "core_airspace", "name": "候选核心空域",
            "kind": "circle", "center": center, "radius_km": radius,
            "style": "proposed", "category": "core_airspace"})
    else:
        result["warnings"].append("核心制空区未给出明确、有效的中心和半径，未绘制候选区域。")
    return result


def build_review_map(candidate_content: str, situation: dict) -> dict:
    """Return display-only objects; no coordinates are inferred from patterns."""
    parsed, error = _parse(candidate_content)
    markers, units, contacts = _context(situation)
    result = {"valid_json": parsed is not None, "error": error, "decision": {}, "analysis": {},
              "markers": markers, "shapes": [], "assignments": [], "warnings": []}
    if parsed is None:
        return result

    warnings = result["warnings"]
    def warn(message):
        if len(warnings) < MAX_WARNINGS and message not in warnings:
            warnings.append(message)

    result["decision"] = {key: _label(parsed.get(key), "", 1000) for key in
                          ("service", "summary", "situation_assessment", "operation_phase", "main_effort")
                          if isinstance(parsed.get(key), str)}
    if isinstance(parsed.get("overall_situation"), dict):
        result["analysis"] = {key: parsed.get(key) for key in
                              ("overall_situation", "own_defense_focus", "enemy_attack_axis", "core_airspace")}
        result["decision"]["summary"] = _label(parsed["overall_situation"].get("assessment"), "", 1000)
        focus = parsed.get("own_defense_focus")
        if isinstance(focus, dict):
            location = _position(focus.get("center"))
            radius = _number(focus.get("radius_km"), 0.001, 10000)
            if location and radius is not None and len(result["shapes"]) < MAX_SHAPES:
                result["shapes"].append({"id": "defense_focus", "name": "己方防御重心",
                    "kind": "circle", "center": location, "radius_km": radius,
                    "style": "proposed", "category": "defense_focus"})
            elif location and len(markers) < MAX_MARKERS:
                markers.append({"id": "defense_focus", "name": "己方防御重心", "kind": "analysis",
                    "lat": location["lat"], "lon": location["lon"], "side": "analysis",
                    "selected": True, "role": "defense_focus", "category": "defense_focus"})
            elif focus.get("center") is not None:
                warn("己方防御重心坐标无效，未绘制。")
        axis = parsed.get("enemy_attack_axis")
        if isinstance(axis, dict):
            start, end = _position(axis.get("start")), _position(axis.get("end"))
            if start and end and len(result["shapes"]) < MAX_SHAPES:
                result["shapes"].append({"id": "enemy_axis", "name": "敌方可能进攻轴线",
                    "kind": "line", "points": [start, end], "style": "axis",
                    "category": "attack_axis"})
            elif axis.get("start") is not None or axis.get("end") is not None:
                warn("敌方进攻轴线端点无效或不完整，未绘制。")
    core = parsed.get("core_airspace")
    if core is not None:
        center = _position(core.get("center")) if isinstance(core, dict) else None
        radius = _number(core.get("radius_km"), 0.001, 10000) if isinstance(core, dict) else None
        if center and radius is not None:
            result["shapes"].append({"id": "core_airspace", "name": "候选核心空域", "kind": "circle",
                                     "center": center, "radius_km": radius, "style": "proposed",
                                     "category": "core_airspace"})
            result["decision"]["core_basis"] = _label(core.get("basis"), "", 1000)
        else:
            warn("核心空域坐标或半径无效，未绘制。")

    calls = parsed.get("skill_calls")
    if calls is not None and not isinstance(calls, list):
        warn("skill_calls 不是数组，未解析任务。")
        calls = []
    if isinstance(calls, list) and len(calls) > MAX_CALLS:
        warn(f"任务数超过 {MAX_CALLS}，地图仅显示前 {MAX_CALLS} 项。")
    for index, call in enumerate((calls or [])[:MAX_CALLS]):
        if not isinstance(call, dict):
            warn(f"第 {index + 1} 项任务不是对象，已跳过。")
            continue
        name = _label(call.get("mission_name"), f"任务 {index + 1}")
        raw_units = call.get("unit_guids")
        unit_guids = [value for value in raw_units[:200] if isinstance(value, str) and value.strip()] if isinstance(raw_units, list) else []
        if raw_units is not None and not isinstance(raw_units, list):
            warn(f"{name} 的 unit_guids 不是数组。")
        selected = []
        for unit_id in unit_guids:
            found = units.get(_guid(unit_id))
            selected.append({"guid": unit_id, "name": found["name"] if found else "快照中未找到",
                             "lat": found["lat"] if found else None, "lon": found["lon"] if found else None,
                             "found": found is not None})
            if not found:
                warn(f"{name} 选择的单元 {_label(unit_id, limit=80)} 不在本次己方态势中。")
            elif found["lat"] is None:
                warn(f"{name} 选择的 {found['name']} 有记录但没有可绘制位置。")
        raw_targets = call.get("target_contact_guids")
        targets = [value for value in raw_targets[:200] if isinstance(value, str) and value.strip()] if isinstance(raw_targets, list) else []
        for target_id in targets:
            if _guid(target_id) not in contacts:
                warn(f"{name} 的目标接触 {_label(target_id, limit=80)} 不在本次可见接触中。")
        area_status, area_summary, pattern = _shape_area(call.get("area"), name, f"call-{index}", result["shapes"], warn)
        result["assignments"].append({"mission_name": name, "skill_id": _label(call.get("skill_id"), ""),
                                      "unit_guids": unit_guids, "units": selected,
                                      "area_summary": area_summary, "area_status": area_status,
                                      "pattern": pattern, "existing_mission_guid": _label(call.get("existing_mission_guid")),
                                      "target_contact_guids": targets})
    selected_ids = {_guid(guid) for assignment in result["assignments"] for guid in assignment["unit_guids"]}
    target_ids = {_guid(guid) for assignment in result["assignments"] for guid in assignment["target_contact_guids"]}
    for marker in markers:
        identifier = _guid(marker["id"])
        if marker["side"] == "friendly" and identifier in selected_ids:
            marker["selected"], marker["role"] = True, "selected_unit"
        elif marker["side"] == "contact" and identifier in target_ids:
            marker["selected"], marker["role"] = True, "selected_target"
    return result
