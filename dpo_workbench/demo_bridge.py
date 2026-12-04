"""Capture the demo Agent's opening joint input without invoking a model or task.

The demo imports run in a short-lived isolated Python process. Its read-only
live collector receives a blue-visible saved WS frame; the planner's first
joint model call is intercepted before any HTTP model request can occur.
"""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any
import urllib.error
from urllib.parse import urlsplit

from .visibility import VisibilityError, filter_raw_ws_situation, sanitize_situation


DEFAULT_API_BASE = "http://127.0.0.1:8050/ApiCtrl/api"
_RESULT_MARKER = "DPO_BRIDGE_RESULT="
_BOOTSTRAP = (
    "import sys; sys.path.insert(0, sys.argv[1]); "
    "from dpo_workbench.demo_bridge import _child_main; _child_main()"
)


class DemoBridgeError(ValueError):
    """The saved opening snapshot cannot form a safe joint Agent input."""


def _same_time(left: str, right: str) -> bool:
    try:
        return datetime.fromisoformat(left.replace("Z", "+00:00")) == datetime.fromisoformat(
            right.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return isinstance(left, str) and isinstance(right, str) and left.replace("T", " ") == right.replace("T", " ")


def _opening_frame(snapshot: Any) -> tuple[dict[str, Any], str, str]:
    if not isinstance(snapshot, dict):
        raise DemoBridgeError("请提供已保存的初始态势快照")
    frame = snapshot.get("situation", snapshot)
    try:
        frame = filter_raw_ws_situation(frame)
    except VisibilityError as exc:
        raise DemoBridgeError(str(exc)) from None
    if not isinstance(frame.get("ScenarioName"), str) or not frame["ScenarioName"].strip():
        raise DemoBridgeError("尚未确认想定已加载完成")
    state = frame.get("ScenarioSimStartOrStop")
    if not (state is False or (type(state) is int and state == 0)):
        raise DemoBridgeError("想定必须处于未开始推演的暂停状态")
    current = snapshot.get("scenario_time") or frame.get("CurrentTime")
    initial = snapshot.get("start_time") or frame.get("StartTime") or frame.get("InitialTime")
    if not isinstance(current, str) or not isinstance(initial, str) or not current or not initial:
        raise DemoBridgeError("快照缺少可核验的想定当前时间或初始时间")
    if not _same_time(current, initial):
        raise DemoBridgeError("快照已进入推演，不能作为开局输入")
    for key in ("CurrentTime", "StartTime", "InitialTime"):
        if frame.get(key) and not _same_time(frame[key], initial):
            raise DemoBridgeError("态势帧时间与初始时间不一致")
    for key in ("time_before", "time_after"):
        if snapshot.get(key) and not _same_time(snapshot[key], initial):
            raise DemoBridgeError("采集前后想定时间并非初始时刻")
    blue = frame["side"][0]
    has_units = bool(blue["activeUnits"]) or any(group["FightTree"] for group in frame.get("FightTree", []))
    if not has_units:
        raise DemoBridgeError("蓝方单位尚未加载，不能形成初始方案")
    return frame, current, initial


def _api_base(value: Any) -> str:
    if not isinstance(value, str) or not value or any(char.isspace() for char in value):
        raise DemoBridgeError("墨子 REST 地址无效")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise DemoBridgeError("墨子 REST 地址无效") from None
    if (parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or (port is not None and not 1 <= port <= 65535)):
        raise DemoBridgeError("墨子 REST 地址必须是无凭据的本机 HTTP 地址")
    return value.rstrip("/")


def build_demo_joint_input(snapshot: dict, demo_root: str | Path, instruction: str, *,
                           api_base: str = DEFAULT_API_BASE, timeout: float = 45,
                           prompt_version: str = "base") -> dict[str, Any]:
    """Return demo-exact ``system_prompt`` and Chat Completions ``prompt``.

    ``snapshot`` is a stored snapshot row containing ``situation``,
    ``scenario_time`` and ``start_time``. The Mozi REST server must still be
    serving that paused opening: it is queried via GET for time, blue loadouts,
    assignments and areas. No cloud model or task creation endpoint is called.
    """
    frame, current, initial = _opening_frame(snapshot)
    if not isinstance(instruction, str) or not instruction.strip():
        raise DemoBridgeError("任务要求不能为空")
    if type(timeout) not in (int, float) or not 1 <= timeout <= 120:
        raise DemoBridgeError("构造超时须为 1 至 120 秒")
    base = _api_base(api_base)
    root = Path(demo_root).expanduser().resolve()
    if not (root / "runtime" / "planning" / "planner.py").is_file() or not (root / "skills").is_dir():
        raise DemoBridgeError("演示项目路径缺少规划器或 Skill 目录")
    if not isinstance(prompt_version, str) or not prompt_version.strip():
        raise DemoBridgeError("提示词版本不能为空")
    payload = {"frame": frame, "current": current, "initial": initial,
               "demo_root": str(root), "instruction": instruction.strip(),
               "api_base": base, "prompt_version": prompt_version}
    # Only essentials are inherited. No model keys or proxy variables enter the
    # child process; local REST GETs are the sole permitted network operation.
    allowed_env = {"SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "TEMP", "TMP", "LANG"}
    child_env = {key: value for key, value in os.environ.items() if key.upper() in allowed_env}
    child_env.update(PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
    try:
        completed = subprocess.run(
            [sys.executable, "-I", "-B", "-c", _BOOTSTRAP, str(Path(__file__).resolve().parent.parent)],
            input=json.dumps(payload, ensure_ascii=False, allow_nan=False), text=True,
            encoding="utf-8", errors="replace", capture_output=True, timeout=timeout,
            cwd=root, env=child_env, check=False,
        )
    except subprocess.TimeoutExpired:
        raise DemoBridgeError("读取演示项目初始态势超时") from None
    except OSError:
        raise DemoBridgeError("无法启动演示项目的只读规划进程") from None
    marker = next((line[len(_RESULT_MARKER):] for line in reversed(completed.stdout.splitlines())
                   if line.startswith(_RESULT_MARKER)), None)
    if marker is None:
        raise DemoBridgeError("演示项目未能返回联合指挥输入")
    try:
        result = json.loads(marker)
    except ValueError:
        raise DemoBridgeError("演示项目返回的联合指挥输入无效") from None
    if not isinstance(result, dict):
        raise DemoBridgeError("演示项目返回的联合指挥输入无效")
    if "error" in result:
        raise DemoBridgeError(result["error"])
    prompt = result.get("prompt")
    if (completed.returncode != 0 or result.get("role") != "joint"
            or not isinstance(result.get("system_prompt"), str)
            or not isinstance(prompt, list) or len(prompt) != 2
            or prompt[0] != {"role": "system", "content": result["system_prompt"]}
            or prompt[1].get("role") != "user" or not isinstance(prompt[1].get("content"), str)):
        raise DemoBridgeError("演示项目联合指挥输入不完整")
    return result


def _child_main() -> None:
    """Run only inside the isolated child process; emit one framed JSON line."""
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        payload = json.load(sys.stdin)
        result = _capture_in_child(payload)
    except Exception as exc:
        # Demo exceptions may include local URLs or raw responses; do not leak
        # those into the UI or logs.
        detail = str(exc) if isinstance(exc, DemoBridgeError) else type(exc).__name__
        if isinstance(exc, urllib.error.URLError):
            detail += f"/{type(exc.reason).__name__}"
        result = {"error": f"演示项目只读态势校验或提示词构造失败：{detail}"}
    print(_RESULT_MARKER + json.dumps(result, ensure_ascii=False, allow_nan=False), flush=True)


def _capture_in_child(payload: dict[str, Any]) -> dict[str, Any]:
    import tempfile
    import urllib.request

    root = Path(payload["demo_root"])
    sys.path.insert(0, str(root))
    api_base = payload["api_base"]
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *_args):
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def get_only(request, *args, **kwargs):
        url = request.full_url if isinstance(request, urllib.request.Request) else str(request)
        method = request.get_method() if isinstance(request, urllib.request.Request) else "GET"
        if method != "GET" or not url.startswith(api_base + "/"):
            raise DemoBridgeError("只允许读取本机墨子 REST 接口")
        return opener.open(request, *args, **kwargs)

    urllib.request.urlopen = get_only
    from agents.model_client import AgentConfig, ChatCompletionClient
    from runtime.mozi.aircraft_loadouts import AircraftLoadoutRegistry
    from runtime.mozi import live_situation
    from runtime.planning.planner import HierarchicalSkillPlanner
    from runtime.skills.registry import SkillRegistry
    from rules.air_asw_area import new_opening_offset_km
    from rules.air_asw_search import search_offset_km, update_asw_search
    from rules.awacs_triggers import next_trigger
    from rules.campaign_phase import evaluate_phase, phase_context
    from rules.f35_sorties import dispatch_window
    from rules.navy_patrol import opening_allowed
    from rules.scenario_timeline import scenario_timeline
    from rules.situation_memory import memory_brief, update_memory

    frame = payload["frame"]
    blue = frame["side"][0]
    blue["name"] = "蓝方"  # Mozi sometimes sends mojibake while side.color is sound.
    live_situation._frame = lambda _host, _port: frame
    with tempfile.TemporaryDirectory(prefix="dpo-demo-opening-") as temporary:
        registry_file = Path(temporary) / "aircraft_loadouts.json"
        situation = live_situation.collect_live_situation(
            api_base=api_base, loadout_registry=AircraftLoadoutRegistry(registry_file))
        if (situation["scenario"].get("running") is not False
                or not _same_time(situation["scenario"]["start_time"], payload["current"])
                or not _same_time(situation["scenario"]["initial_time"], payload["initial"])):
            raise DemoBridgeError("墨子当前态势已不是快照对应的初始暂停状态")
        situation = sanitize_situation(situation)
        if situation.get("known_enemy_airfields") or situation.get("_review_enemy_units"):
            raise DemoBridgeError("态势包含蓝方不可见目标")
        memory = update_memory({}, situation)
        situation["situation_memory"] = memory_brief(memory)
        situation["_service_situation_memory"] = {
            owner: memory_brief(memory, owner)
            for owner in ("air", "awacs", "asw", "navy", "army")
        }
        situation["existing_missions"] = []
        state = {"awacs_flights": {}, "missions": {}, "uncertain": {},
                 "asw_opening_offset_km": new_opening_offset_km()}
        search_state, _, _ = update_asw_search({}, situation)
        awacs_trigger = next_trigger(situation, state)
        deployment_path = root / "config" / "deployment.json"
        deployment = json.loads(deployment_path.read_text(encoding="utf-8-sig")) if deployment_path.is_file() else {}
        enabled = deployment.get("phase_control_enabled", True)
        if type(enabled) is not bool:
            raise DemoBridgeError("阶段开关格式无效")
        phase = phase_context({}, situation, enabled=enabled)
        evaluate_phase(phase, None, situation)  # Same initial observation step as auto-run.
        # A deployment may name a red land target from scenario design before
        # blue has detected it. Do not disclose that name in DPO model input.
        observed_names = {str(row.get("name", "")) for rows in situation["contacts"].values()
                          for row in rows if isinstance(row, dict)}
        configured_land_target = str(deployment.get("navy_land_target_name", ""))
        visible_land_target = configured_land_target if configured_land_target in observed_names else ""
        situation["operational_rules"] = {
            "f35_dispatch": dispatch_window(state, situation),
            "opening_air_allocation": None,
            "navy_patrol_opening_allowed": opening_allowed(state),
            "navy_land_target_name": visible_land_target,
            "asw_opening_offset_km": state["asw_opening_offset_km"],
            "asw_search_offset_km": search_offset_km(search_state),
            "awacs_trigger": awacs_trigger,
            "scenario_time": scenario_timeline(situation.get("scenario")),
            "campaign_phase": phase,
            "intercept_cap_pending": {},
        }
        llm_config = root / "config" / "llm.json"
        config_data = json.loads(llm_config.read_text(encoding="utf-8-sig"))
        objective = config_data.get("objective")
        if not isinstance(objective, str) or not objective.strip():
            raise DemoBridgeError("演示项目缺少 objective")
        config = AgentConfig(base_url="http://127.0.0.1", model="capture-only", objective=objective)

        class CapturedJoint(Exception):
            def __init__(self, result):
                self.result = result

        class CaptureClient:
            def plan(self, role, system, context):
                if role != "joint":
                    raise DemoBridgeError("联合指挥输入前出现其他模型调用")
                ordered = ChatCompletionClient._cache_ordered_context(context)
                user = json.dumps(ordered, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
                if "known_enemy_airfields" in user or "_review_enemy_units" in user or "prior_target_review" in user:
                    raise DemoBridgeError("联合指挥输入包含蓝方不可见历史字段")
                raise CapturedJoint({
                    "role": "joint", "system_prompt": system,
                    "prompt": [{"role": "system", "content": system},
                               {"role": "user", "content": user}],
                })

        planner = HierarchicalSkillPlanner(
            config, SkillRegistry(root / "skills").load(), client=CaptureClient(),
            scenario_id=None, prompt_version=payload["prompt_version"])
        planner.prior_target_review = {}  # Never replay past red-side evidence.
        try:
            planner.plan(situation, payload["instruction"])
        except CapturedJoint as captured:
            return captured.result
    raise DemoBridgeError("联合指挥输入未被截获")


__all__ = ["DemoBridgeError", "build_demo_joint_input"]
