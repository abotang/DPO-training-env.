"""Select the run whose recorded metrics appear in the training monitor."""

from pathlib import Path

from .common import DEFAULT_SAVE_DIR
from .control import metric_source, render_metric_group


def saved_chart_runs():
    root = Path(DEFAULT_SAVE_DIR)
    runs = {}
    for folder in root.glob("*/*/*"):
        if folder.is_dir():
            source = metric_source(folder)
            if source[1]:
                runs[folder.relative_to(root).as_posix()] = source
    return dict(sorted(runs.items(), key=lambda item: item[1][2], reverse=True))


def chart_run_choices():
    return [("跟随本次训练（空闲时显示最近完成的记录）", "auto"), *[(key, key) for key in saved_chart_runs()]]


def show_run_metrics(live_source, selected, group, lang):
    if selected == "auto" and live_source:
        source = live_source
        caption = f"本次训练 · {Path(source[0]).parent.name}"
    else:
        runs = saved_chart_runs()
        key = selected
        if selected == "auto":
            key = next((name for name in runs if (Path(DEFAULT_SAVE_DIR) / name / "train_results.json").is_file()),
                       next(iter(runs), None))
        source = runs.get(key)
        caption = f"历史训练 · {key}" if source else "尚无可绘制的训练记录"
    plot, notice = render_metric_group(source, group, lang)
    return plot, notice, caption
