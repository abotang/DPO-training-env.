import json
import os
import socket
import sys
import webbrowser
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener


DEMO_DATASET = "图书馆排班（模拟训练）"


def registered_datasets(directory):
    try:
        with (directory / "dataset_info.json").open(encoding="utf-8-sig") as stream:
            registry = json.load(stream)
    except (OSError, ValueError):
        return {}
    return registry if isinstance(registry, dict) else {}


def initial_dataset(data_root):
    approved = data_root / "已审核"
    if registered_datasets(approved):
        return approved, None
    demo = data_root / "模拟演示"
    entry = registered_datasets(demo).get(DEMO_DATASET)
    if isinstance(entry, dict) and entry.get("file_name") and (demo / entry["file_name"]).is_file():
        return demo, DEMO_DATASET
    return approved, None


def choose_board_port(dataset_dir):
    """Reuse the local training board when the launcher is opened again."""
    opener = build_opener(ProxyHandler({}))
    preferred = int(os.getenv("GRADIO_SERVER_PORT", "7860"))
    ports = list(dict.fromkeys((preferred, 17868, 17871, 7861)))
    available = None
    for port in ports:
        url = f"http://127.0.0.1:{port}"
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                pass
        except OSError:
            if available is None:
                try:
                    with socket.socket() as probe:
                        probe.bind(("127.0.0.1", port))
                        available = port
                except OSError:
                    continue
            continue
        try:
            with opener.open(url + "/config", timeout=1.5) as response:
                config = json.load(response)
                controls = [item.get("props", {}) for item in config.get("components", [])]
                current_data = any(
                    item.get("elem_id") == "km-training-data-dir" and item.get("value") == str(dataset_dir)
                    for item in controls
                )
                has_device_picker = any(item.get("elem_id") == "km-training-device" for item in controls)
                has_log_tab = any(item.get("elem_id") == "km-log-page" for item in controls)
                has_local_models = any(item.get("elem_id") == "km-local-model" for item in controls)
                has_bundle_import = any(item.get("elem_id") == "km-bundle-upload" for item in controls)
                if current_data and has_device_picker and has_log_tab and has_local_models and has_bundle_import and config.get("title") == "孔明智能体训练":
                    webbrowser.open(url)
                    return None
        except (URLError, OSError, ValueError, AttributeError, TypeError):
            continue
    if available is None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            available = probe.getsockname()[1]
    return available


def main():
    app_root = Path(__file__).resolve().parent
    os.environ.setdefault("KM_BUNDLE_ROOT", str(app_root / "教师数据" / "偏好训练包"))
    dataset_dir, demo_dataset = initial_dataset(app_root / "教师数据")
    if sys.argv[1:2] == ["webui"] and os.getenv("KM_OPEN_BROWSER", "1") != "0":
        port = choose_board_port(dataset_dir)
        if port is None:
            return
        os.environ["GRADIO_SERVER_PORT"] = str(port)

    from llamafactory.webui import common
    common.DEFAULT_DATA_DIR = str(dataset_dir)
    common.DEFAULT_DEMO_DATASET = demo_dataset
    ppo_packages = app_root / "ppo_packages"
    if (ppo_packages / "trl").is_dir():
        os.environ["KONGMING_PPO_PACKAGES"] = str(ppo_packages)

    from llamafactory.cli import main as run_cli
    run_cli()


if __name__ == "__main__":
    main()
