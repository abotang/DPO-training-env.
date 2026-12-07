"""Read one unmodified situation frame and its observed scenario-time bounds.

The adapter reads WebSocket frames and GET /GetScenarioTime only. It deliberately
does not import the runtime, planning rules, or any task execution API.
"""

from __future__ import annotations

import json
import math
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import datetime
from typing import Any

try:
    import websocket
except ImportError:  # Importing the workbench must not require this optional feature.
    websocket = None


MAX_BYTES = 4 * 1024 * 1024
MAX_FRAMES = 3
DEFAULT_WS_URL = "ws://127.0.0.1:8050/ws"
DEFAULT_API_BASE = "http://127.0.0.1:8050/ApiCtrl/api"


class MiddlewareError(ValueError):
    """A safe, user-facing adapter error without raw responses or credentials."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _url(value: Any, name: str, schemes: tuple[str, ...]) -> str:
    if not isinstance(value, str) or not value:
        raise MiddlewareError(f"请填写{name}。")
    if (any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value)
            or "\\" in value or "?" in value or "#" in value):
        raise MiddlewareError(f"{name}不能包含空白、控制字符、查询参数或片段。")
    try:
        parsed = urllib.parse.urlsplit(value)
        port = parsed.port
    except ValueError:
        raise MiddlewareError(f"{name}格式不正确。") from None
    if (parsed.scheme not in schemes or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or (port is not None and not 1 <= port <= 65535)):
        raise MiddlewareError(f"{name}需要有效的 {' / '.join(schemes)} 地址，且不能包含账号或密码。")
    return value.rstrip("/")


def validate_config(data: Any) -> dict[str, Any]:
    """Validate URLs without connecting to either endpoint."""
    if not isinstance(data, dict):
        raise MiddlewareError("中间件配置必须是 JSON 对象。")
    timeout = data.get("timeout", 15)
    if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
            or timeout < 1 or timeout > 20 or not math.isfinite(timeout)):
        raise MiddlewareError("中间件超时必须为 1 至 20 秒之间的数值。")
    return {
        "ws_url": _url(data.get("ws_url", DEFAULT_WS_URL), "WebSocket 地址", ("ws", "wss")),
        "api_base": _url(data.get("api_base", DEFAULT_API_BASE), "REST API 地址", ("http", "https")),
        "timeout": timeout,
    }


def _invalid_constant(value):
    raise ValueError("Non-finite JSON value")


def _json(raw: str | bytes) -> Any:
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8-sig")
    return json.loads(raw, parse_constant=_invalid_constant)


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _read_time(config: dict[str, Any]) -> dict[str, str]:
    request = urllib.request.Request(config["api_base"] + "/GetScenarioTime", method="GET",
                                     headers={"Accept": "application/json"})
    try:
        with urllib.request.build_opener(_NoRedirect()).open(request, timeout=config["timeout"]) as response:
            raw = response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        status = exc.code
        exc.close()
        if 300 <= status < 400:
            raise MiddlewareError("想定时间接口返回重定向；请直接填写最终 REST API 地址。") from None
        raise MiddlewareError(f"想定时间接口读取失败（HTTP {status}）。") from None
    except (socket.timeout, TimeoutError):
        raise MiddlewareError("读取想定时间超时，请检查中间件是否运行。") from None
    except (urllib.error.URLError, OSError, ValueError):
        raise MiddlewareError("无法连接想定时间接口，请检查 REST API 地址和中间件状态。") from None
    if len(raw) > MAX_BYTES:
        raise MiddlewareError("想定时间响应超过 4 MiB，已停止本次采集。")
    try:
        payload = _json(raw)
    except (UnicodeError, ValueError, RecursionError):
        raise MiddlewareError("想定时间接口未返回有效 JSON。") from None
    if (not isinstance(payload, dict) or type(payload.get("code")) is not int
            or payload["code"] != 0 or not isinstance(payload.get("data"), dict)):
        raise MiddlewareError("想定时间接口返回失败状态或缺少 data 对象。")
    data = payload["data"]
    current = _text(data.get("CurrentTime"))
    if not current:
        raise MiddlewareError("想定时间接口缺少 CurrentTime，无法确认本次态势的想定时间。")
    return {"CurrentTime": current, "StartTime": _text(data.get("StartTime"))}


def _inflate(raw: bytes, window_bits: int) -> bytes:
    inflater = zlib.decompressobj(window_bits)
    result = inflater.decompress(raw, MAX_BYTES + 1)
    if len(result) > MAX_BYTES or inflater.unconsumed_tail:
        raise MiddlewareError("态势帧解压后超过 4 MiB，已停止本次采集。")
    if not inflater.eof or inflater.unused_data:
        raise zlib.error("Incomplete or trailing compressed data")
    return result


def _decode_frame(raw: Any) -> Any:
    if isinstance(raw, str):
        try:
            encoded_size = len(raw.encode("utf-8"))
        except UnicodeError:
            return None
        if encoded_size > MAX_BYTES:
            raise MiddlewareError("态势帧超过 4 MiB，已停止本次采集。")
        try:
            return _json(raw)
        except (ValueError, RecursionError):
            return None
    if not isinstance(raw, bytes):
        return None
    if len(raw) > MAX_BYTES:
        raise MiddlewareError("态势帧超过 4 MiB，已停止本次采集。")
    # Some middleware versions send plain UTF-8 JSON in a binary frame.
    try:
        return _json(raw)
    except (UnicodeError, ValueError, RecursionError):
        pass
    for window_bits in (-zlib.MAX_WBITS, zlib.MAX_WBITS):
        try:
            return _json(_inflate(raw, window_bits))
        except (zlib.error, UnicodeError, ValueError, RecursionError) as exc:
            if isinstance(exc, MiddlewareError):
                raise
    return None


def _read_frame(config: dict[str, Any]) -> dict[str, Any]:
    connection = None
    deadline = time.monotonic() + config["timeout"]
    try:
        connection = websocket.create_connection(config["ws_url"], timeout=config["timeout"], redirect_limit=0)
        for _ in range(MAX_FRAMES):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise MiddlewareError("读取态势帧超时，请确认中间件正在推送想定态势。")
            connection.settimeout(remaining)
            raw = connection.recv()
            if raw is None or raw == "" or raw == b"":
                raise MiddlewareError("中间件 WebSocket 已断开，未采集到有效态势。")
            state = _decode_frame(raw)
            if isinstance(state, dict) and isinstance(state.get("side"), list):
                return state
        raise MiddlewareError("读取 3 帧后仍未获得有效态势（需要包含 side 数组的 JSON 对象）。")
    except MiddlewareError:
        raise
    except Exception:
        # WebSocket exceptions can contain response bodies and full URL details.
        raise MiddlewareError("无法读取中间件 WebSocket 态势，请检查地址、连接及推送状态。") from None
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass


def _parsed_time(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def _check_time_bounds(before: dict[str, str], after: dict[str, str]):
    start_before, start_after = before["StartTime"], after["StartTime"]
    if start_before and start_after and start_before != start_after:
        parsed_before, parsed_after = _parsed_time(start_before), _parsed_time(start_after)
        if parsed_before is None or parsed_after is None or parsed_before != parsed_after:
            raise MiddlewareError("采集期间想定起始时间发生变化，可能切换了想定；请重新采集。")
    current_before, current_after = _parsed_time(before["CurrentTime"]), _parsed_time(after["CurrentTime"])
    if current_before is not None and current_after is not None:
        try:
            moved_backwards = current_after < current_before
        except TypeError:  # Do not invent a timezone for an unspecified timestamp.
            moved_backwards = False
        if moved_backwards:
            raise MiddlewareError("采集期间想定时间发生回退，可能重置了想定；请重新采集。")


def _capture_parts(config: dict[str, Any]) -> tuple[dict[str, str], dict[str, Any], dict[str, str]]:
    config = validate_config(config)
    if websocket is None or not callable(getattr(websocket, "create_connection", None)):
        raise MiddlewareError("读取中间件态势需要 websocket-client，请运行：python -m pip install websocket-client")
    before = _read_time(config)
    state = _read_frame(config)
    after = _read_time(config)
    return before, state, after


def _snapshot_payload(before: dict[str, str], state: dict[str, Any], after: dict[str, str],
                      source: str) -> dict[str, Any]:
    frame_time = _text(state.get("CurrentTime"))
    return {
        "situation": state, "source": source,
        "scenario_name": _text(state.get("ScenarioName")),
        "scenario_id": _text(state.get("ScenarioGuid")) or _text(state.get("ScenarioID")),
        "scenario_time": frame_time or after["CurrentTime"],
        "start_time": after["StartTime"] or before["StartTime"],
        "time_source": "websocket.CurrentTime" if frame_time else "rest.after.CurrentTime",
        "time_before": before["CurrentTime"], "time_after": after["CurrentTime"],
    }


def capture_situation(config: dict[str, Any]) -> dict[str, Any]:
    """Read a later-stage frame, preserving the non-atomic REST time bounds."""
    before, state, after = _capture_parts(config)
    _check_time_bounds(before, after)
    return _snapshot_payload(before, state, after, "middleware")


def _same_time(left: str, right: str) -> bool:
    if not left or not right:
        return False
    parsed_left, parsed_right = _parsed_time(left), _parsed_time(right)
    if parsed_left is not None and parsed_right is not None:
        return parsed_left == parsed_right
    return left == right


def is_initial_situation(capture: dict[str, Any]) -> bool:
    """Advisory check for a live preview; saving still uses the strict gate."""
    state = capture.get("situation", {})
    if not isinstance(state, dict) or not _text(state.get("ScenarioName")) or not state.get("side"):
        return False
    run_state = state.get("ScenarioSimStartOrStop")
    if run_state is not False and not (type(run_state) is int and run_state == 0):
        return False
    start = capture.get("start_time", "")
    return bool(start and _same_time(capture.get("time_before", ""), start)
                and _same_time(capture.get("time_after", ""), start)
                and ("CurrentTime" not in state or _same_time(_text(state["CurrentTime"]), start)))


def capture_initial_situation(config: dict[str, Any]) -> dict[str, Any]:
    """Capture only a loaded, stopped scenario still at its original start time.

    A paused scenario that has advanced is not an initial situation. Each REST
    observation and an available frame timestamp must independently agree with
    the start time; no state is inferred from an absent run/stop flag.
    """
    instruction = "无法确认初始态势，请重新加载想定并保持未运行。"
    try:
        before, state, after = _capture_parts(config)
        _check_time_bounds(before, after)
    except MiddlewareError as exc:
        raise MiddlewareError(f"{exc} {instruction}") from None
    if not _text(state.get("ScenarioName")) or not state.get("side"):
        raise MiddlewareError(f"未确认想定已加载完成；{instruction}")
    run_state = state.get("ScenarioSimStartOrStop")
    stopped = run_state is False or (type(run_state) is int and run_state == 0)
    if not stopped:
        raise MiddlewareError(f"想定已开始推演或运行状态不明确；{instruction}")
    if (not _same_time(before["CurrentTime"], before["StartTime"])
            or not _same_time(after["CurrentTime"], after["StartTime"])):
        raise MiddlewareError(f"想定已开始推演或缺少起始时间；{instruction}")
    if "CurrentTime" in state and not _same_time(_text(state["CurrentTime"]), after["StartTime"]):
        raise MiddlewareError(f"态势帧时间与想定起始时间不一致；{instruction}")
    return _snapshot_payload(before, state, after, "middleware.initial")
