"""Install the read-only DPO preview layer into this PC's Mozi 2D frontend.

The installer changes one HTML script tag and copies one standalone JS file.
It keeps an index.html backup before the first change and never calls Mozi APIs.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import os
from pathlib import Path
import shutil


DEFAULT_MOZI_HTML = Path.home() / "Desktop" / "zf" / "nginx-1.18.0 - H" / "html" / "2D"
SDK_SCRIPT = '<script src="/femap/FreeXOnline.js"></script>'
PREVIEW_SCRIPT = '<script src="/femap/dpo-preview.js"></script>'


def install(html_dir: Path, source: Path) -> dict[str, Path | bool]:
    html_dir = html_dir.resolve(strict=True)
    source = source.resolve(strict=True)
    index = html_dir / "index.html"
    femap = html_dir / "femap"
    if not index.is_file() or not femap.is_dir():
        raise ValueError("找不到墨子 2D 前端的 index.html 和 femap 目录")
    if source.name != "mozi_overlay.js":
        raise ValueError("叠层脚本来源文件不正确")
    text = index.read_text(encoding="utf-8-sig")
    if SDK_SCRIPT not in text:
        raise ValueError("墨子前端未包含预期的 FreeXOnline.js，未修改文件")
    destination = femap / "dpo-preview.js"
    changed_index = PREVIEW_SCRIPT not in text
    if changed_index:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = html_dir / f"index.html.before-dpo-{stamp}.bak"
        counter = 1
        while backup.exists():
            backup = html_dir / f"index.html.before-dpo-{stamp}-{counter}.bak"
            counter += 1
        shutil.copy2(index, backup)
    else:
        backup = None
    script_bytes = source.read_bytes()
    if not destination.exists() or destination.read_bytes() != script_bytes:
        temp_script = destination.with_name(destination.name + f".{os.getpid()}.tmp")
        temp_script.write_bytes(script_bytes)
        os.replace(temp_script, destination)
    if changed_index:
        updated = text.replace(SDK_SCRIPT, SDK_SCRIPT + "\n    " + PREVIEW_SCRIPT, 1)
        temp_index = index.with_name(index.name + f".{os.getpid()}.tmp")
        temp_index.write_text(updated, encoding="utf-8", newline="")
        os.replace(temp_index, index)
    return {"index": index, "script": destination,
            "backup": backup, "changed_index": changed_index}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Install DPO map preview in local Mozi frontend")
    parser.add_argument("--mozi-html", type=Path, default=DEFAULT_MOZI_HTML)
    args = parser.parse_args(argv)
    source = Path(__file__).resolve().parent / "dpo_workbench" / "mozi_overlay.js"
    result = install(args.mozi_html, source)
    print(f"Mozi 2D preview: {result['script']}")
    print(f"Index: {result['index']}")
    if result["backup"]:
        print(f"Backup: {result['backup']}")
    print("Installed" if result["changed_index"] else "Already linked; script refreshed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
