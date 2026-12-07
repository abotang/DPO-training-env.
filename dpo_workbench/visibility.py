"""Project Mozi situations to facts visible to the blue side.

The raw WebSocket feed may contain every side's units. This module never uses
the red-side tree to decide whether a contact is visible: only the blue side's
own contact list can supply a red target. Unknown fields and uncertain side
markers are discarded.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any


class VisibilityError(ValueError):
    """The supplied situation cannot be safely classified as blue-visible."""


_FRAME_FIELDS = frozenset({
    "ScenarioName", "ScenarioGuid", "ScenarioID", "CurrentTime", "StartTime",
    "EndTime", "DurationTime", "ScenarioStartTime", "InitialTime",
    "ScenarioSimStartOrStop",
})
_SIDE_FIELDS = frozenset({"id", "name", "color", "SideColor"})
_UNIT_FIELDS = frozenset({
    "id", "name", "UnitType", "subType", "Latitude", "Longitude", "lat", "lon",
    "CurrentSpeed", "Damage", "FuelRec", "AirCraftInFacility", "HostGuid",
    "hostGuid", "ParentUnitID", "SideID", "sideId", "SideColor", "color",
    "CA", "Component", "HostUnit", "HostUnitGuid", "IsGroup", "IsLeader",
    "IsPlanne", "Mission", "MissionGuid", "UnitStatus", "Weapon", "category",
    "categoryName", "classification", "heading", "icon", "platformType",
    "platformTypeRuleKey", "rule", "sideID",
})
_CONTACT_FIELDS = _UNIT_FIELDS | frozenset({
    "actualUnitId", "ActualUnitID", "actualUnitGuid", "IsEnemy", "isEnemy",
    "SideName", "sideName",
})
_SIDE_ID_FIELDS = ("SideID", "sideId")
_ENEMY_FIELDS = ("IsEnemy", "isEnemy")
_BLUE_COLOR = "#0000ff"
_RED_COLOR = "#ff0000"
_MAX_TREE_DEPTH = 12


def _scalar_fields(row: dict[str, Any], allowed: frozenset[str]) -> dict[str, Any]:
    """Copy only JSON scalar properties; arbitrary nested objects may hide units."""
    return {key: value for key, value in row.items()
            if key in allowed and (value is None or type(value) in (str, int, float, bool))}


def _is_blue_side(row: Any) -> bool:
    if not isinstance(row, dict):
        return False
    color = row.get("color", row.get("SideColor"))
    if isinstance(color, str) and color.strip():
        return color.strip().lower() == _BLUE_COLOR
    name = row.get("name")
    return isinstance(name, str) and ("蓝" in name or name.strip().lower() in {"blue", "blue side"})


def _belongs_to_blue(row: dict[str, Any], blue_id: str) -> bool:
    for key in _SIDE_ID_FIELDS:
        value = row.get(key)
        if value is not None and str(value).strip("{}").lower() != blue_id:
            return False
    for key in ("SideColor", "color"):
        color = row.get(key)
        if isinstance(color, str) and color.strip().lower() == _RED_COLOR:
            return False
    name = row.get("SideName", row.get("sideName"))
    if isinstance(name, str) and "红" in name:
        return False
    return True


def _unit(row: Any, blue_id: str, depth: int = 0) -> dict[str, Any] | None:
    if not isinstance(row, dict) or depth > _MAX_TREE_DEPTH or not _belongs_to_blue(row, blue_id):
        return None
    if not isinstance(row.get("id"), str) or not row["id"]:
        return None
    result = _scalar_fields(row, _UNIT_FIELDS)
    children = row.get("children")
    if isinstance(children, list) and depth < _MAX_TREE_DEPTH:
        result["children"] = [item for child in children
                              if (item := _unit(child, blue_id, depth + 1)) is not None]
    return result


def _red_contact(row: Any, blue_id: str, blue_unit_ids: set[str]) -> dict[str, Any] | None:
    if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
        return None
    color = row.get("SideColor", row.get("color"))
    color = color.strip().lower() if isinstance(color, str) else ""
    flags = [row[key] for key in _ENEMY_FIELDS if key in row]
    # A contradictory explicit marker is ambiguous, so it must not be kept.
    if color and color != _RED_COLOR:
        return None
    if any(flag is not True for flag in flags):
        return None
    side_name = row.get("SideName", row.get("sideName"))
    if isinstance(side_name, str) and ("蓝" in side_name or "中立" in side_name):
        return None
    marked_red = color == _RED_COLOR or bool(flags) or (
        isinstance(side_name, str) and "红" in side_name)
    if not marked_red:
        return None
    for key in _SIDE_ID_FIELDS:
        value = row.get(key)
        if value is not None and str(value).strip("{}").lower() == blue_id:
            return None
    actual = next((row.get(key) for key in ("actualUnitId", "ActualUnitID", "actualUnitGuid")
                   if row.get(key)), None)
    if actual is not None and str(actual).strip("{}").lower() in blue_unit_ids:
        return None
    return _scalar_fields(row, _CONTACT_FIELDS)


def _unit_ids(rows: list[dict[str, Any]]) -> set[str]:
    found: set[str] = set()
    def visit(row: dict[str, Any]) -> None:
        found.add(str(row["id"]).strip("{}").lower())
        for child in row.get("children", []):
            visit(child)
    for row in rows:
        visit(row)
    return found


def filter_raw_ws_situation(frame: Any) -> dict[str, Any]:
    """Return a fresh raw-frame-shaped object with blue units and red contacts.

    Exactly one identifiable blue side is required. Every other side, global
    unit tree, unknown field and contact without reliable red evidence is
    discarded. This function does not mutate its input or query Mozi.
    """
    if not isinstance(frame, dict) or not isinstance(frame.get("side"), list):
        raise VisibilityError("态势缺少 side 数组，无法确认蓝方可见范围")
    candidates = [row for row in frame["side"] if _is_blue_side(row)]
    if len(candidates) != 1 or not isinstance(candidates[0].get("id"), str) or not candidates[0]["id"]:
        raise VisibilityError("无法唯一确认蓝方及其 ID")
    blue = candidates[0]
    blue_id = blue["id"].strip("{}").lower()
    # Mozi omits blue.contacts entirely when there are no observed targets.
    # An explicitly present non-list remains ambiguous and must be rejected.
    if not isinstance(blue.get("activeUnits"), list) or not isinstance(blue.get("contacts", []), list):
        raise VisibilityError("蓝方单位或接触清单格式不明确")
    active = [item for raw in blue["activeUnits"]
              if (item := _unit(raw, blue_id)) is not None]
    fight_tree = []
    for group in frame.get("FightTree", []):
        if not isinstance(group, dict) or str(group.get("SideID", "")).strip("{}").lower() != blue_id:
            continue
        if not isinstance(group.get("FightTree"), list):
            continue
        fight_tree.append({"SideID": group["SideID"], "FightTree": [
            item for raw in group["FightTree"]
            if (item := _unit(raw, blue_id)) is not None]})
    blue_ids = _unit_ids(active)
    for group in fight_tree:
        blue_ids.update(_unit_ids(group["FightTree"]))
    contacts = [item for raw in blue.get("contacts", [])
                if (item := _red_contact(raw, blue_id, blue_ids)) is not None]
    visible_side = _scalar_fields(blue, _SIDE_FIELDS)
    visible_side["activeUnits"] = active
    visible_side["contacts"] = contacts
    result = _scalar_fields(frame, _FRAME_FIELDS)
    result["side"] = [visible_side]
    if fight_tree:
        result["FightTree"] = fight_tree
    return result


def _privileged_key(key: str) -> bool:
    normalized = key.casefold().replace("_", "").replace("-", "")
    return (normalized.startswith(("enemy", "red", "hostile", "opponent", "reviewenemy", "knownenemy", "knownred"))
            or normalized.startswith("review")
            or normalized in {"knownenemyairfields", "knownredairfields"}
            or "红方" in key)


def _strip_privileged(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _strip_privileged(item) for key, item in value.items()
                if isinstance(key, str) and not _privileged_key(key)}
    if isinstance(value, list):
        return [_strip_privileged(item) for item in value]
    return deepcopy(value)


def _processed_unit(row: Any, blue_id: str, depth: int = 0) -> dict[str, Any] | None:
    if not isinstance(row, dict) or depth > _MAX_TREE_DEPTH:
        return None
    color = row.get("SideColor", row.get("color"))
    if isinstance(color, str) and color.strip().lower() == _RED_COLOR:
        return None
    if blue_id:
        for key in ("side_guid", "sideGuid", "SideGuid", "SideID", "sideId", "sideID"):
            value = row.get(key)
            if value is not None and str(value).strip("{}").lower() != blue_id:
                return None
    result = dict(row)
    if isinstance(result.get("children"), list):
        result["children"] = [item for child in result["children"]
                              if (item := _processed_unit(child, blue_id, depth + 1)) is not None]
    else:
        result.pop("children", None)
    return result


def _processed_contact(row: Any, blue_id: str, blue_unit_ids: set[str]) -> dict[str, Any] | None:
    if not isinstance(row, dict):
        return None
    color = row.get("SideColor", row.get("color"))
    if color is not None and (not isinstance(color, str) or color.strip().lower() != _RED_COLOR):
        return None
    if any(row.get(key) is False for key in _ENEMY_FIELDS):
        return None
    if blue_id:
        for key in ("side_guid", "sideGuid", "SideGuid", "SideID", "sideId", "sideID"):
            value = row.get(key)
            if value is not None and str(value).strip("{}").lower() == blue_id:
                return None
    for key in ("actual_unit_guid", "actualUnitId", "ActualUnitID", "actualUnitGuid"):
        actual = row.get(key)
        if actual is not None and str(actual).strip("{}").lower() in blue_unit_ids:
            return None
    return row


def _processed_own_ids(units: dict[str, list[dict[str, Any]]]) -> set[str]:
    found: set[str] = set()
    def visit(row: dict[str, Any], depth: int = 0) -> None:
        if depth > _MAX_TREE_DEPTH:
            return
        identifier = row.get("guid") or row.get("id")
        if identifier:
            found.add(str(identifier).strip("{}").lower())
        for child in row.get("children", []):
            visit(child, depth + 1)
    for rows in units.values():
        for row in rows:
            visit(row)
    return found


def filter_processed_situation(situation: Any) -> dict[str, Any]:
    """Copy a processed ``{units, contacts}`` state and drop privileged keys.

    The existing unit/contact grouping is retained. Explicit contradictory
    side and color markers are removed. Rows with no such marker rely on the
    provenance of the existing blue-side collector; arbitrary processed rows
    cannot be independently classified after their source has been discarded.
    """
    if (not isinstance(situation, dict) or not isinstance(situation.get("units"), dict)
            or not isinstance(situation.get("contacts"), dict)):
        raise VisibilityError("已处理态势须包含 units 和 contacts 对象")
    result = _strip_privileged(situation)
    side = result.get("side")
    blue_id = str(side.get("guid") or side.get("id") or "").strip("{}").lower() if isinstance(side, dict) else ""
    for group, rows in result["units"].items():
        if not isinstance(rows, list):
            raise VisibilityError(f"已处理态势 units.{group} 须为数组")
        result["units"][group] = [item for row in rows
                                  if (item := _processed_unit(row, blue_id)) is not None]
    own_guids = _processed_own_ids(result["units"])
    for group, rows in result["contacts"].items():
        if not isinstance(rows, list):
            raise VisibilityError(f"已处理态势 contacts.{group} 须为数组")
        result["contacts"][group] = [item for row in rows
                                     if (item := _processed_contact(row, blue_id, own_guids)) is not None]
    return result


def sanitize_situation(situation: dict) -> dict:
    """Sanitize Mozi states and preserve unrelated game JSON for compatibility.

    A Mozi-looking shape with missing blue visibility evidence is rejected.
    The returned object is independent from the supplied one.
    """
    if not isinstance(situation, dict):
        raise VisibilityError("态势须为 JSON 对象")
    if isinstance(situation.get("side"), list):
        return filter_raw_ws_situation(situation)
    if "side" in situation and (not isinstance(situation["side"], dict)
                                or any(key in situation["side"] for key in ("activeUnits", "contacts"))):
        raise VisibilityError("墨子推演方格式不明确，无法确认蓝方可见范围")
    if isinstance(situation.get("units"), dict) and isinstance(situation.get("contacts"), dict):
        return filter_processed_situation(situation)
    if isinstance(situation.get("units"), dict) or isinstance(situation.get("contacts"), dict):
        raise VisibilityError("已处理态势缺少 units 或 contacts 对象")
    if any(key in situation for key in ("FightTree", "ScenarioSimStartOrStop", "activeUnits")):
        raise VisibilityError("疑似墨子态势缺少可核验的 side 数组")
    return deepcopy(situation)


__all__ = ["VisibilityError", "filter_raw_ws_situation", "filter_processed_situation",
           "sanitize_situation"]
