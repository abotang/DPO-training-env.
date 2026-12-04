"""Read a bounded window of demo Agent events into unlabelled review items.

The input is the exact pair of messages sent by ``agents.model_client._complete``:
the logged ``input.system`` and compact JSON encoding of ``input.context``.
This module reads text only. It never calls a model or executes a plan.

``parse_demo_trace(path)`` returns a list accepted by ``Store.import_items``.
``scan_demo_trace(path)`` additionally returns fixed, content-free skip counts and
whether the bounded window of the log was truncated. ``from_end=True`` selects
the most recent complete event lines. Both raise
``DemoTraceError`` only for unusable arguments or unreadable files. A large
events.jsonl file is scanned from its beginning by default, up to 8 MiB / 1000
events; the rest is not loaded into memory.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path


MAX_TRACE_BYTES = 8 * 1024 * 1024
MAX_EVENTS = 1000
MAX_ITEMS = 500  # Store.import_items accepts at most 500 at once.
ALLOWED_AGENTS = frozenset({"joint", "component_air", "component_awacs",
                            "component_asw", "component_navy", "component_army"})


class DemoTraceError(ValueError):
    """A fixed, non-sensitive log import error."""


def _strict_float(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("nonfinite")
    return value


def _reject_constant(_raw: str):
    raise ValueError("nonfinite")


def _json_object(raw: str):
    try:
        value = json.loads(raw, parse_float=_strict_float,
                           parse_constant=_reject_constant)
    except (TypeError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _norm_key(key: str) -> str:
    return "".join(char.casefold() for char in key if char.isalnum())


def _red_unit_marked(value) -> bool:
    """Spot explicitly red records inside purported friendly unit containers."""
    stack = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, list):
            stack.extend(current)
        elif isinstance(current, dict):
            if any(_norm_key(key) in {"red", "redside", "enemy", "opponent"} or
                   "红" in key for key in current if isinstance(key, str)):
                return True
            for key in ("side_name", "SideName", "side", "side_color", "SideColor", "color"):
                marker = current.get(key)
                if isinstance(marker, str) and ("红" in marker or marker.strip().casefold() in ("#ff0000", "red")):
                    return True
                if isinstance(marker, dict) and ("红" in str(marker.get("name") or "") or
                                                 str(marker.get("color") or "").casefold() == "#ff0000"):
                    return True
            if current.get("is_enemy") is True or current.get("is_friendly") is False:
                return True
            stack.extend(current.values())
    return False


def _privileged_context(context: dict) -> bool:
    """Reject any input with global red inventory or unobserved layout data."""
    forbidden_when_present = {"reviewenemyunits", "reviewcontacts", "fighttree"}
    forbidden_when_nonempty = {"enemyunits", "redunits", "globalenemyunits",
                               "enemyactiveunits", "allunits", "globalunits",
                               "opponentunits", "knownenemyairfields"}
    stack = [context]
    while stack:
        current = stack.pop()
        if isinstance(current, list):
            stack.extend(current)
            continue
        if not isinstance(current, dict):
            continue
        for key, value in current.items():
            if not isinstance(key, str):
                return True
            normalized = _norm_key(key)
            if normalized in forbidden_when_present:
                return True
            if normalized in forbidden_when_nonempty and value:
                return True
            if normalized in {"side", "sides"} and isinstance(value, list):
                return True  # The raw WS side list includes omniscient red units.
            if normalized == "side" and isinstance(value, dict) and (
                "红" in str(value.get("name") or "") or
                str(value.get("color") or "").strip().casefold() == "#ff0000"):
                return True
            if normalized in {"units", "ownunits", "friendlycontext"} and _red_unit_marked(value):
                return True
            if normalized == "source" and value == "scenario_layout":
                return True
            stack.append(value)
    return False


def _game_time(context: dict) -> str:
    situation = context.get("situation")
    scenario = situation.get("scenario") if isinstance(situation, dict) else None
    memory = context.get("situation_memory")
    options = (
        scenario.get("start_time") if isinstance(scenario, dict) else None,
        memory.get("last_sim_time") if isinstance(memory, dict) else None,
    )
    for value in options:
        if isinstance(value, str) and 1 <= len(value) <= 35:
            try:
                datetime.fromisoformat(value)
            except ValueError:
                continue
            return value
    return ""


def _text(value, limit: int) -> str:
    return value if isinstance(value, str) and 0 < len(value) <= limit else ""


def _pair_key(event: dict):
    session = _text(event.get("session_id"), 128)
    call_id = _text(event.get("call_id"), 128)
    return (session, call_id) if session and call_id else None


def _item(source: dict, completion: dict):
    agent = source.get("agent")
    if agent not in ALLOWED_AGENTS or completion.get("agent") != agent:
        return None, "role_mismatch"
    if source.get("cycle") != completion.get("cycle") or source.get("attempt") != completion.get("attempt"):
        return None, "call_mismatch"
    info = source.get("input")
    if not isinstance(info, dict):
        return None, "invalid_input"
    system = _text(info.get("system"), 40000)
    context = info.get("context")
    if not system or not isinstance(context, dict):
        return None, "invalid_input"
    if _privileged_context(context):
        return None, "privileged_context"
    scopes = [value for value in (source.get("visibility_scope"),
                                  info.get("visibility_scope"),
                                  context.get("visibility_scope")) if value is not None]
    if not scopes or any(value != "blue_observed_only" for value in scopes):
        # Older traces can carry red layout indirectly in joint_directive text.
        # Only a producer that explicitly attests blue-only visibility may pass.
        return None, "unverified_visibility"
    game_time = _game_time(context)
    if not game_time:
        return None, "missing_game_time"
    try:
        prompt = json.dumps(context, ensure_ascii=False, allow_nan=False,
                            separators=(",", ":"))
    except (TypeError, ValueError, RecursionError):
        return None, "invalid_input"
    if not 0 < len(prompt) <= 200000:
        return None, "input_too_large"
    raw_output = _text(completion.get("raw_output"), 200000)
    if not raw_output or _json_object(raw_output) is None:
        return None, "invalid_output"
    model = _text(completion.get("model"), 200)
    if not model or (source.get("model") and source.get("model") != model):
        return None, "model_mismatch"
    metadata = {"session_id": source["session_id"], "call_id": source["call_id"],
                "agent": agent, "game_time": game_time}
    for field in ("cycle", "attempt"):
        value = source.get(field)
        if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 1000000:
            metadata[field] = value
    title = f"演示追踪 · {agent} · {game_time}"
    return {"title": title[:160], "system_prompt": system, "prompt": prompt,
            "tags": [f"角色:{agent}", f"游戏时间:{game_time}"],
            "candidates": [{"content": raw_output, "source": "demo_trace",
                            "model": model, "metadata": metadata}]}, ""


def _read_window(stream, total_size: int, max_bytes: int, max_events: int,
                 from_end: bool):
    """Return complete JSONL lines in original order, within both limits."""
    if from_end:
        start = max(0, total_size - max_bytes)
        stream.seek(start)
        consumed = 0
        if start:
            stream.seek(start - 1)
            previous = stream.read(1)
            stream.seek(start)
            if previous != b"\n":
                # The byte window starts within an event. Discard its tail.
                partial = stream.readline(max_bytes + 1)
                if len(partial) > max_bytes:
                    return [], max_bytes, True
                consumed += len(partial)
        lines = deque(maxlen=max_events)
        complete_count = 0
        while consumed < max_bytes:
            remaining = max_bytes - consumed
            line = stream.readline(remaining + 1)
            if not line:
                break
            if len(line) > remaining or (not line.endswith(b"\n") and stream.tell() < total_size):
                break
            consumed += len(line)
            if line.strip():
                lines.append(line)
                complete_count += 1
        return list(lines), consumed, start > 0 or complete_count > max_events or stream.tell() < total_size

    lines = []
    consumed = 0
    while len(lines) < max_events and consumed < max_bytes:
        remaining = max_bytes - consumed
        line = stream.readline(remaining + 1)
        if not line:
            break
        if len(line) > remaining or (not line.endswith(b"\n") and stream.tell() < total_size):
            break
        consumed += len(line)
        if line.strip():
            lines.append(line)
    return lines, consumed, consumed < total_size


def scan_demo_trace(path: str | Path, *, max_bytes: int = MAX_TRACE_BYTES,
                    max_events: int = MAX_EVENTS, from_end: bool = False) -> dict:
    """Scan a bounded log window and return items, counters, and truncation.

    Result keys: ``items`` (Store.import_items list), ``scanned_events``,
    ``bytes_read``, ``truncated``, and ``skipped`` (fixed reason -> count).
    No log contents or paths are ever included in errors or skip reasons.
    """
    if (not isinstance(from_end, bool)
            or not isinstance(max_bytes, int) or isinstance(max_bytes, bool)
            or not 1 <= max_bytes <= MAX_TRACE_BYTES
            or not isinstance(max_events, int) or isinstance(max_events, bool)
            or not 1 <= max_events <= MAX_EVENTS):
        raise DemoTraceError("日志读取上限无效")
    try:
        source_path = Path(path)
        total_size = source_path.stat().st_size
        stream = source_path.open("rb")
    except (OSError, TypeError, ValueError):
        raise DemoTraceError("无法读取演示日志") from None

    items = []
    skipped = {}
    pending = {}
    seen_calls = set()
    invalid_calls = set()
    retried_calls = set()
    seen_items = set()

    def skip(reason):
        skipped[reason] = skipped.get(reason, 0) + 1

    with stream:
        lines, consumed, truncated = _read_window(stream, total_size, max_bytes, max_events, from_end)
        event_count = 0
        for line in lines:
            event_count += 1
            try:
                row = _json_object(line.decode("utf-8-sig"))
            except UnicodeError:
                row = None
            if row is None:
                skip("invalid_event")
                continue
            kind = row.get("event")
            if kind not in {"input", "output", "format_retry"}:
                continue
            key = _pair_key(row)
            if key is None:
                skip("missing_call_id")
                continue
            if kind == "format_retry":
                retried_calls.add(key)
            elif kind == "input":
                if key in pending or key in seen_calls:
                    invalid_calls.add(key)
                    pending.pop(key, None)
                    skip("duplicate_call")
                elif key not in invalid_calls:
                    pending[key] = row
            else:
                source = pending.pop(key, None)
                if source is None or key in seen_calls or key in invalid_calls:
                    skip("unpaired_output")
                    continue
                seen_calls.add(key)
                if key in retried_calls:
                    # A retry changes the actual system message; the original
                    # input.system is no longer the prompt of this raw output.
                    skip("format_retry")
                    continue
                item, reason = _item(source, row)
                if reason:
                    skip(reason)
                    continue
                identity = hashlib.sha256(json.dumps(
                    [item["system_prompt"], item["prompt"], item["candidates"][0]["content"]],
                    ensure_ascii=False, separators=(",", ":")).encode("utf-8")).digest()
                if identity in seen_items:
                    skip("duplicate_item")
                    continue
                seen_items.add(identity)
                items.append(item)
                if len(items) >= MAX_ITEMS:
                    break
    return {"items": items, "scanned_events": event_count, "bytes_read": consumed,
            "truncated": truncated, "skipped": skipped}


def parse_demo_trace(path: str | Path, *, max_bytes: int = MAX_TRACE_BYTES,
                     max_events: int = MAX_EVENTS, from_end: bool = False) -> list[dict]:
    """Return safe, unlabelled records ready for ``Store.import_items``."""
    return scan_demo_trace(path, max_bytes=max_bytes, max_events=max_events,
                           from_end=from_end)["items"]
