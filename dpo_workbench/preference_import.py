"""Convert explicit single-turn preferences to candidates for human confirmation."""
from __future__ import annotations


def _text(value, name, *, optional=False):
    if not isinstance(value, str) or (not optional and not value.strip()):
        raise ValueError(f"{name} 必须是文本" if optional else f"{name} 必须是非空文本")
    return value


def _message(message, role, name):
    if (not isinstance(message, dict) or set(message) != {"role", "content"}
            or message["role"] != role):
        raise ValueError(f"{name} 应为单条 {role} 消息，只支持 role 和 content 字段")
    return _text(message["content"], name, optional=role == "system")


def _chat_prompt(messages):
    if len(messages) not in (1, 2):
        raise ValueError("仅支持单轮对话，prompt 需包含一条用户消息，可在前面添加一条系统消息")
    system = _message(messages[0], "system", "系统提示词") if len(messages) == 2 else ""
    return system, _message(messages[-1], "user", "用户输入")


def normalize_import_item(item):
    """Keep native rows intact. Never infer or confirm a pair automatically."""
    if not isinstance(item, dict):
        raise ValueError("输入记录必须是对象")
    if "chosen" not in item and "rejected" not in item:
        return item
    if "chosen" not in item or "rejected" not in item:
        raise ValueError("偏好数据必须同时提供 chosen 和 rejected")
    if "candidates" in item:
        raise ValueError("不能混用 candidates 和 chosen / rejected")
    if {"review_history", "chosen_id", "rejected_id", "case_id"} & item.keys():
        raise ValueError("审计记录不能直接作为偏好数据导入，请使用训练格式")
    if ("instruction" in item) == ("prompt" in item):
        raise ValueError("偏好数据必须且只能提供 prompt 或 instruction 中的一种")
    if "history" in item and item["history"] != []:
        raise ValueError("仅支持单轮偏好，不能导入带有历史消息的 history")

    allowed = {"chosen", "rejected", "title", "tags", "source", "history"}
    chat = isinstance(item.get("prompt"), list)
    metadata = {}
    if "instruction" in item:
        allowed.update({"instruction", "input", "system"})
        format_name = "llamafactory"
        instruction = _text(item["instruction"], "instruction", optional=True)
        extra = _text(item.get("input", ""), "input", optional=True)
        prompt = _text("\n".join(part for part in (instruction, extra) if part), "用户输入")
        system = _text(item.get("system", ""), "system", optional=True)
        # Keep the boundary even when either part contains newlines.
        metadata["instruction_length"] = len(instruction)
    else:
        allowed.add("prompt")
        format_name = "trl"
        if chat:
            system, prompt = _chat_prompt(item["prompt"])
        else:
            allowed.update({"system", "system_prompt"})
            if "system" in item and "system_prompt" in item:
                raise ValueError("不能同时提供 system 和 system_prompt")
            system = _text(item.get("system", item.get("system_prompt", "")), "系统提示词", optional=True)
            prompt = _text(item["prompt"], "prompt")
    unknown = item.keys() - allowed
    if unknown:
        raise ValueError("偏好数据含无法保留的字段：" + "、".join(sorted(unknown)))

    source = _text(item.get("source", f"import:{format_name}"), "来源")
    candidates = []
    for key, label in (("chosen", "good"), ("rejected", "bad")):
        answer = item[key]
        if chat:
            if not isinstance(answer, list) or len(answer) != 1:
                raise ValueError(f"{key} 必须只包含一条助手消息")
            content = _message(answer[0], "assistant", key)
        else:
            content = _text(answer, key)
        candidates.append({
            "content": content, "source": source, "label": label,
            "metadata": {**metadata, "import_format": format_name, "preference": key},
        })
    return {
        **{key: item[key] for key in ("title", "tags") if key in item},
        "system_prompt": system, "prompt": prompt, "candidates": candidates,
    }
