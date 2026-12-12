"""Small HTML views for the local training studio. All user content is escaped."""
from html import escape
import os
from pathlib import Path
import re

from .dpo_bundle import PREFIX, inspect_bundle


def bundle_root():
    fallback = Path(__file__).resolve().parents[4] / "教师数据" / "偏好训练包"
    return Path(os.getenv("KM_BUNDLE_ROOT") or fallback)


def batches():
    root = bundle_root()
    if not root.is_dir():
        return []
    try:
        paths = [p for p in root.iterdir() if re.fullmatch(PREFIX + r"[a-f0-9]{16}", p.name)
                 and p.is_dir() and not p.is_symlink()]
        return [p.name for p in sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True)]
    except OSError:
        return []


def open_batch(name):
    if not name or name not in batches():
        raise ValueError("未找到此批次，请刷新列表或重新导入。")
    path = bundle_root() / name
    inspect_bundle(path)
    return path


def facts(template, stage, batch, steps, cutoff, device):
    label = {"Supervised Fine-Tuning": "SFT", "Pre-Training": "PT", "Reward Modeling": "RM"}.get(stage, stage)
    try:
        per_device = f"{int(batch) * int(steps):,}"
        context = f"{int(cutoff):,}"
    except (TypeError, ValueError):
        per_device = context = "—"
    fields = [("训练方式", label), ("计算设备", device), ("每设备有效批次", per_device), ("截断长度", context)]
    return template.replace("<!--km-facts-->", "".join(
        f"<div><small>{title}</small><strong>{escape(str(value or '—'))}</strong></div>"
        for title, value in fields
    ))


def bundle_summary(info):
    if not info:
        return '<p class="km-hint">可直接导入偏好工作台导出的 LLaMA-Factory 训练包，也可手动选择数据集。</p>'
    verification = "按固定验证集逐轮评估" if info["eval_pairs"] else "仅训练，未包含独立验证集"
    fields = [("训练对", info["train_pairs"]), ("验证对", info["eval_pairs"]), ("独立组", info["groups"])]
    counts = "".join(f"<div><b>{n:,}</b><span>{label}</span></div>" for label, n in fields)
    warning = ""
    if info.get("review_case_count"):
        warning = '<p class="km-warning">此批次存在循环偏好，请在工作台复核。</p>'
    return (f'<div class="km-bundle-counts">{counts}</div><p class="km-verified">校验通过 · {verification}</p>'
            f'<p class="km-hint">批次 {escape(info["revision"][:16])} · 沿用导出划分</p>{warning}')


def pair_preview(rows, offset):
    """Return None to keep Gradio's native JSON fallback for other schemas."""
    fields = ("instruction", "input", "system", "chosen", "rejected")
    if not rows or not all(isinstance(r, dict) and all(isinstance(r.get(k, ""), str) for k in fields)
                           and all(r.get(k) for k in ("instruction", "chosen", "rejected")) for r in rows):
        return None
    result = []
    for index, row in enumerate(rows, offset + 1):
        prompt = "\n".join(filter(None, [row.get("system"), row["instruction"], row.get("input")]))
        result.append(f'<article class="km-pair"><h3>偏好对 {index}</h3>'
                      f'<details><summary>查看公共输入 · {len(prompt):,} 字</summary>'
                      f'<pre>{escape(prompt)}</pre></details><div class="km-answer-grid">')
        for key, title in (("chosen", "优选回答"), ("rejected", "劣选回答")):
            answer = row[key]
            result.append(f'<section class="km-{key}"><h4>{title}<span>{len(answer):,} 字</span></h4>'
                          f'<pre>{escape(answer)}</pre></section>')
        result.append("</div></article>")
    return "".join(result)


def action_feedback(message):
    if not message:
        return ""
    # Render plain text, never interpolate tool output as HTML.
    text = str(message).strip()
    command = "llamafactory-cli train" in text
    if command:
        text = re.sub(r"(?im)(--[\w-]*(?:api[_-]?key|token|password|secret)\s+).*", r"\1[已隐藏]", text)
        text = text.replace("```bash", "").replace("```", "").strip()
    title = "训练命令预览" if command else "最近操作"
    return (f'<section class="km-response"><h3>{title}</h3>'
            f'<pre>{escape(text if command else text[-1600:])}</pre></section>')
