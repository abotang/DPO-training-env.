"""Install only the local board source files into a clean, pinned checkout."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys


UPSTREAM = "7af909522a951e3ad9f022ea6f88b6755257eaa5"
PACKAGE = Path(__file__).resolve().parent


def git(repo: Path, *args: str) -> bytes:
    # Do not refresh the index or let inherited Git variables retarget a checkout.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1")
    result = subprocess.run(
        ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", *args],
        cwd=repo, env=env, capture_output=True,
    )
    if result.returncode:
        raise ValueError(result.stderr.decode("utf-8", "replace").strip() or "Git 校验失败")
    return result.stdout


def source_files(root: Path, library: Path):
    for name in ("open_board.py", "启动训练界面.cmd"):
        yield PACKAGE / name, root / name
    yield PACKAGE / "extras/board_metrics.py", library / "extras/board_metrics.py"
    overlay = sorted(p for p in (PACKAGE / "overlay").iterdir() if p.suffix in {".py", ".html", ".css"})
    if not overlay:
        raise ValueError("没有找到训练面板源码")
    for source in overlay:
        yield source, library / "webui" / source.name


def install(root: Path, *, check: bool = False) -> int:
    root = root.resolve(strict=True)
    repo = root / "LlamaFactory"
    if not repo.is_dir() or repo.resolve() != repo or not (repo / ".git").exists():
        raise ValueError("目标下必须有独立的 LlamaFactory Git 仓库")
    if git(repo, "rev-parse", "HEAD").decode().strip() != UPSTREAM:
        raise ValueError(f"LlamaFactory 版本不匹配，请使用提交 {UPSTREAM}")
    if git(repo, "status", "--porcelain=v1", "--untracked-files=all"):
        raise ValueError("LlamaFactory 工作区有改动或未跟踪文件，请使用干净的副本")

    library = repo / "src/llamafactory"
    patch = PACKAGE / "upstream.patch"
    changed = git(repo, "apply", "--numstat", "-z", str(patch)).rstrip(b"\0").split(b"\0")
    for record in changed:
        relative = record.split(b"\t", 2)[-1].decode("utf-8")
        path = repo / relative
        if (path.suffix != ".py" or not path.is_file() or path.resolve() != path
                or not path.is_relative_to(library)):
            raise ValueError(f"补丁目标必须是库内已有的 Python 文件，发现 {relative}")
        git(repo, "ls-files", "--error-unmatch", "--", relative)

    pending = {}
    for source, target in source_files(root, library):
        if source.resolve(strict=True) != source or not source.is_file():
            raise ValueError(f"无效的源文件 {source}")
        if not target.parent.is_dir() or target.resolve() != target or target.is_symlink():
            raise ValueError(f"请检查目标路径 {target}")
        content = source.read_bytes()
        if target.exists():
            if not target.is_file() or target.read_bytes() != content:
                raise ValueError(f"保留现有文件，已停止安装 {target}")
        else:
            pending[target] = content
    git(repo, "apply", "--check", str(patch))
    if check:
        return len(pending)

    # Exclusive creation also protects files added after the preflight. Git
    # applies the patch as a unit after all the extra sources are in place.
    created = []
    try:
        for path, content in pending.items():
            with path.open("xb") as stream:
                created.append(path)
                stream.write(content)
        git(repo, "apply", str(patch))
    except (OSError, ValueError):
        for path in reversed(created):
            path.unlink(missing_ok=True)
        raise
    return len(pending)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="校验或安装本地训练面板源码")
    parser.add_argument("root", type=Path, help="包含 LlamaFactory 目录的本地训练根目录")
    parser.add_argument("--check", action="store_true", help="只校验版本、补丁和目标文件")
    args = parser.parse_args(argv)
    try:
        count = install(args.root, check=args.check)
    except (OSError, ValueError) as exc:
        print(f"安装检查未通过。{exc}", file=sys.stderr)
        return 1
    if args.check:
        print(f"校验通过。补丁可应用，待新增 {count} 个文件。未写入磁盘。")
    else:
        print(f"面板源码安装完成，已新增 {count} 个文件。训练环境和依赖需另行准备。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
