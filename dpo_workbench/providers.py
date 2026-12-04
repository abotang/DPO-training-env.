"""Small OpenAI-compatible client and bounded, in-process generation jobs.

Only an explicit ``GenerationManager.start`` call contacts a provider. Secrets
stay in worker memory; neither HTTP error bodies nor request headers are stored.
"""

from __future__ import annotations

import copy
import hashlib
import ipaddress
import json
import math
import os
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from typing import Any

from .analysis_agent import AnalysisError, validate_analysis_json


MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_ACTIVE_JOBS = 2
MAX_FINISHED_JOBS = 100


class ProviderError(ValueError):
    """A provider failure whose message is safe to show to the user."""


class ActiveGenerationError(ValueError):
    """A case cannot be removed while its generation worker may still write."""


def default_enable_thinking(base_url: str, model: str) -> bool | None:
    """Use the existing Aliyun Flash configuration without extending other APIs."""
    try:
        hostname = (urllib.parse.urlsplit(base_url).hostname or "").lower()
    except (TypeError, ValueError):
        return None
    if ((hostname == "maas.aliyuncs.com" or hostname.endswith(".maas.aliyuncs.com"))
            and isinstance(model, str)
            and (model == "deepseek-v4.1-flash" or model.startswith("deepseek-v4.1-flash-"))):
        return False
    return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Do not forward an Authorization header to a redirected destination.
        return None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _number(value: Any, name: str, minimum: float, maximum: float,
            integer: bool = False) -> int | float:
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or value < minimum or value > maximum or not math.isfinite(value)
            or (integer and not isinstance(value, int))):
        raise ProviderError(f"{name} 必须在 {minimum:g} 至 {maximum:g} 之间。")
    return value


def _configuration(provider: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(provider, dict):
        raise ProviderError("模型配置无效。")
    config = dict(provider)
    base_url = config.get("base_url", "")
    model = config.get("model", "")
    if not isinstance(base_url, str) or not isinstance(model, str) or not model.strip():
        raise ProviderError("请填写模型接口地址和模型名称。")
    try:
        parsed = urllib.parse.urlsplit(base_url.strip())
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError:
        raise ProviderError("模型接口地址格式不正确。") from None
    if (parsed.scheme not in ("http", "https") or not hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or "\\" in base_url
            or any(ord(char) < 33 for char in base_url.strip())):
        raise ProviderError("模型接口应为不含密钥、查询参数的 HTTP(S) 地址。")
    is_loopback = hostname.lower() == "localhost"
    try:
        is_loopback = is_loopback or ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        pass
    if parsed.scheme == "http" and not is_loopback:
        raise ProviderError("远程模型接口必须使用 HTTPS；HTTP 仅支持本机地址。")
    base_url = base_url.strip().rstrip("/")
    config["base_url"] = base_url
    config["endpoint"] = (base_url if parsed.path.rstrip("/").endswith("/chat/completions")
                          else base_url + "/chat/completions")
    config["model"] = model.strip()
    config["temperature"] = _number(config.get("temperature", 0.7), "温度", 0, 2)
    config["max_tokens"] = _number(config.get("max_tokens", 2048), "最大输出 token 数", 1, 65536, True)
    config["timeout"] = _number(config.get("timeout", 120), "超时秒数", 10, 180)
    thinking = config.get("enable_thinking", default_enable_thinking(base_url, config["model"]))
    if thinking is not None and not isinstance(thinking, bool):
        raise ProviderError("思考模式必须为开启、关闭或接口默认。")
    config["enable_thinking"] = thinking
    key = config.get("api_key")
    if not key:
        env_name = config.get("api_key_env", "")
        if not isinstance(env_name, str):
            raise ProviderError("密钥环境变量名称无效。")
        key = os.environ.get(env_name, "") if env_name else ""
    if not isinstance(key, str) or "\r" in key or "\n" in key:
        raise ProviderError("API 密钥格式无效。")
    key = key.strip()
    if not key and not is_loopback:
        raise ProviderError("未读取到 API 密钥，请设置配置中的环境变量，或在模型设置中填写本次会话密钥。")
    config["api_key"] = key
    return config


def _http_error(status: int) -> str:
    if status in (301, 302, 303, 307, 308):
        return "模型接口返回重定向；请直接填写最终 API 地址，密钥不会被转发。"
    if status == 401:
        return "模型接口认证失败（401），请检查 API 密钥。"
    if status == 403:
        return "模型接口拒绝访问（403），请检查账号权限或区域限制。"
    if status == 404:
        return "模型接口不存在（404），请检查 Base URL 和模型名称。"
    if status == 429:
        return "模型接口限流或额度不足（429），请检查额度并稍后重试。"
    if status >= 500:
        return f"模型服务暂时不可用（{status}），请稍后重试。"
    return f"模型接口拒绝请求（{status}），请检查模型名称及生成参数。"


def generate_response(provider: dict[str, Any], prompt: str,
                      system_prompt: str = "", *, json_output: bool = False) -> dict[str, Any]:
    """Generate one complete text response, without retries or disk writes."""
    config = _configuration(provider)
    if not isinstance(prompt, str) or not prompt.strip() or not isinstance(system_prompt, str):
        raise ProviderError("输入内容不能为空，且输入和系统提示词必须为文本。")
    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": prompt})
    body = {
        "model": config["model"], "messages": messages,
        "temperature": config["temperature"], "max_tokens": config["max_tokens"],
        "stream": False,
    }
    if json_output:
        body["response_format"] = {"type": "json_object"}
    if config["enable_thinking"] is not None:
        body["enable_thinking"] = config["enable_thinking"]
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if config["api_key"]:
        headers["Authorization"] = "Bearer " + config["api_key"]
    request = urllib.request.Request(
        config["endpoint"], data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers, method="POST",
    )
    started = time.monotonic()
    try:
        opener = urllib.request.build_opener(_NoRedirect())
        with opener.open(request, timeout=config["timeout"]) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        status = exc.code
        exc.close()
        raise ProviderError(_http_error(status)) from None
    except (socket.timeout, TimeoutError):
        raise ProviderError("模型接口请求超时；未自动重试，请确认后重新生成。") from None
    except urllib.error.URLError:
        raise ProviderError("无法连接模型接口，请检查地址、网络和 HTTPS 证书。") from None
    except (OSError, ValueError):
        raise ProviderError("模型接口请求失败，请检查网络和接口配置。") from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ProviderError("模型返回内容超过 4 MiB，本次结果未保存。")
    try:
        payload = json.loads(raw.decode("utf-8"))
        choice = payload["choices"][0]
        content = choice["message"]["content"]
        finish_reason = choice.get("finish_reason")
    except (UnicodeError, json.JSONDecodeError, KeyError, IndexError, TypeError, AttributeError):
        raise ProviderError("模型返回格式不兼容：需要 choices[0].message.content 文本。") from None
    if not isinstance(content, str) or not content.strip():
        reasoning = choice["message"].get("reasoning_content")
        if isinstance(reasoning, str) and reasoning.strip():
            raise ProviderError("模型仅返回思考内容，未返回最终回答；可关闭思考模式或提高最大输出 tokens 后重试。")
        raise ProviderError("模型返回了空回答或非文本内容，本次结果未保存。")
    if finish_reason == "length":
        raise ProviderError("回答达到输出长度上限，内容可能被截断；请提高最大输出 token 数后重试。")
    if finish_reason == "content_filter":
        raise ProviderError("回答被模型服务过滤，本次结果未保存。")
    if json_output:
        try:
            decision = json.loads(content, parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()))
        except (ValueError, RecursionError):
            raise ProviderError("模型回答不是有效 JSON，请检查模型的结构化输出支持。") from None
        if not isinstance(decision, dict):
            raise ProviderError("模型回答的顶层必须是 JSON 对象。")
    usage = {}
    raw_usage = payload.get("usage")
    if isinstance(raw_usage, dict):
        for key in ("prompt_tokens", "completion_tokens", "total_tokens", "input_tokens", "output_tokens"):
            count = raw_usage.get(key)
            if isinstance(count, int) and not isinstance(count, bool) and 0 <= count <= 10**12:
                usage[key] = count
    # Only allow-list fields, so arbitrary provider data cannot enter audit exports.
    metadata = {
        "provider_id": config.get("id", ""), "provider_name": config.get("name", ""),
        "base_url": config["base_url"], "model": config["model"],
        "temperature": config["temperature"], "max_tokens": config["max_tokens"],
        "enable_thinking": config["enable_thinking"],
        "latency_ms": round((time.monotonic() - started) * 1000), "usage": usage,
        "finish_reason": finish_reason if finish_reason in ("stop", "tool_calls", "function_call") else None,
        "input_sha256": hashlib.sha256((system_prompt + "\0" + prompt).encode("utf-8")).hexdigest(),
        "json_output": bool(json_output),
    }
    return {"content": content, "model": config["model"], "metadata": metadata}


class GenerationManager:
    """At most two daemon workers; no persistent queue or automatic API retries."""

    def __init__(self, store):
        self.store = store
        self._lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._closed = False

    def start(self, case_id: str, provider_id: str, count: int = 2) -> dict[str, str]:
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 4:
            raise ValueError("每次采集数量必须是 1 至 4 的整数。")
        detail = self.store.get_case(case_id)
        case = detail["case"]
        provider = _configuration(self.store.get_provider(provider_id, include_secret=True))
        prompt, system_prompt = case["prompt"], case.get("system_prompt", "")
        analysis_format = (detail.get("context") or {}).get("analysis_output_format")
        legacy_analysis_json = analysis_format == "json"
        json_output = legacy_analysis_json or (analysis_format != "text" and any(
            isinstance(tag, str) and tag.startswith("角色:") for tag in case.get("tags", [])))
        with self._lock:
            if self._closed:
                raise ValueError("平台正在关闭，不能开始新的采集任务。")
            # Deletion uses this same lock. Recheck after the earlier read so a
            # removed case cannot acquire a new worker from stale case data.
            self.store.get_case(case_id)
            active = [job for job in self._jobs.values() if job["status"] in ("queued", "running")]
            if any(job["case_id"] == case_id for job in active):
                raise ValueError("该输入已有采集任务正在运行，请等待完成。")
            if len(active) >= MAX_ACTIVE_JOBS:
                raise ValueError("已有两个采集任务正在运行，请等待其中一个完成。")
            job_id = uuid.uuid4().hex
            self._jobs[job_id] = {
                "id": job_id, "case_id": case_id, "status": "queued", "completed": 0,
                "attempted": 0, "total": count, "error": "", "errors": [],
                "created_at": _now(), "updated_at": _now(),
            }
        thread = threading.Thread(
            target=self._run, args=(job_id, provider, prompt, system_prompt, json_output, analysis_format),
            name=f"dpo-generate-{job_id[:8]}", daemon=True,
        )
        try:
            thread.start()
        except RuntimeError:
            with self._lock:
                self._jobs.pop(job_id, None)
            raise ValueError("无法启动采集任务，请稍后重试。") from None
        return {"job_id": job_id}

    def _assert_case_idle(self, case_id: str):
        if any(job["case_id"] == case_id and job["status"] in ("queued", "running")
               for job in self._jobs.values()):
            raise ActiveGenerationError("该输入仍在生成回答，请等待完成后再删除。")

    def delete_candidate(self, candidate_id: str):
        with self._lock:
            case_id = self.store.candidate_case_id(candidate_id)
            self._assert_case_idle(case_id)
            return self.store.delete_candidate(candidate_id)

    def delete_case(self, case_id: str):
        with self._lock:
            self._assert_case_idle(case_id)
            return self.store.delete_case(case_id)

    def get(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            if job_id not in self._jobs:
                raise KeyError("采集任务不存在或已过期。")
            return copy.deepcopy(self._jobs[job_id])

    def _run(self, job_id: str, provider: dict[str, Any], prompt: str,
             system_prompt: str, json_output: bool, analysis_format: str | None = None):
        with self._lock:
            job = self._jobs[job_id]
            job["status"] = "running"
            job["updated_at"] = _now()
            count, case_id = job["total"], job["case_id"]
        for index in range(count):
            with self._lock:
                closing = self._closed
            if closing:
                with self._lock:
                    job["errors"].append("平台正在关闭，剩余采集已停止。")
                break
            error = None
            try:
                result = generate_response(provider, prompt, system_prompt, json_output=json_output)
                if analysis_format == "json":
                    try:
                        validate_analysis_json(result["content"], prompt)
                    except AnalysisError as exc:
                        # A structurally poor but readable JSON answer is a
                        # useful rejected candidate for DPO, so keep it.
                        result["metadata"]["analysis_schema_valid"] = False
                        result["metadata"]["analysis_validation_error"] = str(exc)
                    else:
                        result["metadata"]["analysis_schema_valid"] = True
                if analysis_format in ("json", "text"):
                    result["metadata"]["analysis_output_format"] = analysis_format
                result["metadata"]["job_id"] = job_id
                result["metadata"]["sample_index"] = index + 1
                self.store.add_candidate(case_id, {
                    "content": result["content"], "source": "cloud", "model": result["model"],
                    "metadata": result["metadata"],
                })
            except (ProviderError, AnalysisError) as exc:
                error = str(exc)
            except Exception:
                # Store failures or third-party exceptions may embed sensitive data.
                error = "生成结果未能保存，请检查本地数据目录及候选回答是否重复。"
            with self._lock:
                job["attempted"] += 1
                if error:
                    job["errors"].append(f"第 {index + 1} 份回答：{error}")
                else:
                    job["completed"] += 1
                job["updated_at"] = _now()
        with self._lock:
            job["status"] = "failed" if job["errors"] else "completed"
            job["error"] = "；".join(job["errors"])
            job["updated_at"] = _now()
            finished = [key for key, item in self._jobs.items()
                        if item["status"] in ("completed", "failed")]
            for key in finished[:-MAX_FINISHED_JOBS]:
                del self._jobs[key]

    def close(self):
        """Stop starting work; an in-flight request finishes within its timeout."""
        with self._lock:
            self._closed = True
