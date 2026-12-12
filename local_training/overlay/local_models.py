"""Discover complete model weights already present on this computer."""

import json
from pathlib import Path

from huggingface_hub.constants import HF_HUB_CACHE

from .common import get_template, load_config, save_config


def has_local_weights(path: Path) -> bool:
    if not path.is_dir() or not (path / "config.json").is_file():
        return False
    if (path / "adapter_config.json").is_file():
        return False
    try:
        config = json.loads((path / "config.json").read_text(encoding="utf-8-sig"))
        if not isinstance(config, dict) or not config.get("model_type"):
            return False
        for name in ("model.safetensors.index.json", "pytorch_model.bin.index.json"):
            index_path = path / name
            if index_path.is_file():
                index = json.loads(index_path.read_text(encoding="utf-8-sig"))
                weights = index.get("weight_map")
                if not isinstance(weights, dict) or not weights:
                    return False
                files = set(weights.values())
                return all(
                    isinstance(name, str) and Path(name).name == name and (path / name).is_file()
                    and (path / name).stat().st_size > 0 for name in files
                )
        return any((path / name).is_file() and (path / name).stat().st_size > 0
                   for name in ("model.safetensors", "pytorch_model.bin"))
    except (OSError, ValueError, TypeError):
        return False


def _add_model(models: dict, path, label=None):
    candidate = Path(path).expanduser()
    if not has_local_weights(candidate):
        return
    resolved = str(candidate.resolve())
    if resolved in models.values():
        return
    name = label or candidate.name
    if candidate.parent.name == "snapshots" and candidate.parent.parent.name.startswith("models--"):
        name = label or candidate.parent.parent.name.split("--", 2)[-1]
    base_name = name
    suffix = 2
    while name in models:
        name = f"{base_name} ({suffix})"
        suffix += 1
    models[name] = resolved


def local_model_paths() -> dict[str, str]:
    config = load_config()
    models = {}
    for name, path in (config.get("path_dict") or {}).items():
        if isinstance(name, str) and isinstance(path, str) and path:
            _add_model(models, path, name)
    app_root = Path(__file__).resolve().parents[4]
    # Bound discovery to common model locations, rather than recursively scanning disks.
    roots = [Path("D:/"), Path.home() / "models", app_root / "models"]
    for root in roots:
        if root.is_dir():
            for path in root.iterdir():
                if path.is_dir():
                    _add_model(models, path)
    caches = [Path(HF_HUB_CACHE)]
    if config.get("cache_dir"):
        caches.append(Path(config["cache_dir"]))
    for cache in caches:
        if cache.is_dir():
            for path in cache.glob("models--*/snapshots/*"):
                _add_model(models, path)
    return models


def initial_local_model():
    models = local_model_paths()
    previous = load_config().get("last_model")
    return previous if previous in models else next(iter(models), None)


def local_model_info(model_name):
    path = local_model_paths().get(model_name, "")
    template = get_template(model_name) if model_name else "default"
    if path and template == "default":
        config = json.loads((Path(path) / "config.json").read_text(encoding="utf-8-sig"))
        if config.get("model_type") == "qwen2":
            template = "qwen"
    return path, template


def register_local_path(path, language, hub_name):
    candidate = Path(path).expanduser()
    if not has_local_weights(candidate):
        raise ValueError("该目录需要模型 config.json 和完整的 Safetensors 或 PyTorch 权重。")
    models = local_model_paths()
    _add_model(models, candidate)
    resolved = str(candidate.resolve())
    name = next(name for name, location in models.items() if location == resolved)
    save_config(language, hub_name, name, resolved)
    return models, name
