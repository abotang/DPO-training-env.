"""Loopback-only HTTP server for the DPO workbench."""
from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
import threading
from urllib.parse import parse_qs, urlsplit
import webbrowser

from .providers import ActiveGenerationError, GenerationManager
from .store import NotFound, ReviewConflict, ValidationError
from .scenario_store import ScenarioStore as Store
from .middleware import capture_situation, capture_initial_situation, is_initial_situation
from .visibility import sanitize_situation
from .review_map import build_analysis_text_map, build_review_map
from .demo_trace import scan_demo_trace
from .demo_bridge import build_demo_joint_input
from .analysis_agent import AnalysisError, validate_analysis_json

WEB_DIR = Path(__file__).parent / "web"
DEFAULT_DEMO_TRACE = Path.home() / "Desktop" / "wyp模型演示" / "runs" / "agent_monitor" / "events.jsonl"
DEFAULT_DEMO_ROOT = Path.home() / "Desktop" / "wyp模型演示"
MAX_BODY = 8 * 1024 * 1024


class WorkbenchServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, store):
        self.store = store
        self.manager = GenerationManager(store)
        self.csrf_token = secrets.token_urlsafe(32)
        super().__init__(address, Handler)

    def server_close(self):
        self.manager.close()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    server_version = "DPOWorkbench/1.0"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(20)

    def log_message(self, *_args):
        # Prompt text, keys and URL parameters do not belong in a server log.
        pass

    def _send(self, data, status=200, mime="application/json; charset=utf-8", filename=None):
        if isinstance(data, (dict, list)):
            data = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
        elif isinstance(data, str):
            data = data.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(data)

    def _guard(self, mutation=False):
        port = self.server.server_address[1]
        permitted = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if self.headers.get("Host", "").lower() not in permitted:
            self._send({"error": "仅允许本机访问"}, 403)
            return False
        origin = self.headers.get("Origin")
        if origin and origin.lower() not in {f"http://{host}" for host in permitted}:
            self._send({"error": "拒绝跨站访问"}, 403)
            return False
        if self.headers.get("Sec-Fetch-Site") == "cross-site":
            self._send({"error": "拒绝跨站访问"}, 403)
            return False
        if mutation and not secrets.compare_digest(self.headers.get("X-DPO-Token", ""), self.server.csrf_token):
            self._send({"error": "页面会话已失效，请刷新后重试"}, 403)
            return False
        return True

    def _body(self):
        if self.headers.get_content_type() != "application/json":
            raise ValidationError("请求必须使用 application/json")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ValidationError("无效请求长度") from None
        if not 0 < length <= MAX_BODY:
            raise ValidationError("请求不能为空，且不能超过 8 MB")
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"), parse_constant=lambda value: (_ for _ in ()).throw(ValueError("invalid constant")))
        except (UnicodeDecodeError, ValueError):
            raise ValidationError("JSON 格式无效") from None
        if not isinstance(body, dict):
            raise ValidationError("请求内容必须是 JSON 对象")
        return body

    def _route(self, method):
        if not self._guard(method != "GET"):
            # Windows can reset a closing connection with unread POST data,
            # hiding the 403 that was just sent. Discard only a bounded body.
            self.close_connection = True
            try:
                remaining = int(self.headers.get("Content-Length", "0"))
                if 0 < remaining <= MAX_BODY:
                    self.connection.settimeout(.25)
                    while remaining:
                        chunk = self.rfile.read(min(remaining, 65536))
                        if not chunk:
                            break
                        remaining -= len(chunk)
            except (OSError, ValueError):
                pass
            return
        path = urlsplit(self.path).path.rstrip("/") or "/"
        query = parse_qs(urlsplit(self.path).query)
        store = self.server.store
        if method == "GET":
            assets = {"/": ("index.html", "text/html; charset=utf-8"), "/index.html": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8"), "/review.js": ("review.js", "text/javascript; charset=utf-8"), "/style.css": ("style.css", "text/css; charset=utf-8")}
            if path in assets:
                name, mime = assets[path]
                return self._send((WEB_DIR / name).read_bytes(), mime=mime)
            if path == "/mozi-overlay.js":
                return self._send((Path(__file__).parent / "mozi_overlay.js").read_bytes(),
                                  mime="text/javascript; charset=utf-8")
            if path == "/api/bootstrap":
                return self._send({"csrf_token": self.server.csrf_token, "preference_workflow": 2,
                                   "stats": store.stats(), "providers": store.list_providers(),
                                   "cases": store.list_cases(), "snapshots": store.list_snapshots(),
                                   "templates": store.list_templates(), "middleware": store.get_middleware_config()})
            if path == "/api/snapshots":
                return self._send({"snapshots": store.list_snapshots()})
            if path == "/api/templates":
                return self._send({"templates": store.list_templates()})
            if path == "/api/middleware/config":
                return self._send({"middleware": store.get_middleware_config()})
            if path == "/api/middleware/live":
                capture = capture_situation(store.get_middleware_config())
                visible = sanitize_situation(capture["situation"])
                return self._send({"live": {**capture, "situation": visible},
                                   "initial_ready": is_initial_situation(capture)})
            if path == "/api/cases":
                return self._send({"cases": store.list_cases(query.get("search", [""])[0], query.get("status", ["all"])[0])})
            if path == "/api/export/preview":
                return self._send(store.export_preview(query.get("eval_ratio", [.1])[0]))
            if path == "/api/export":
                format = query.get("format", ["trl"])[0]
                split = query.get("split", ["all"])[0]
                ratio = query.get("eval_ratio", [.1])[0]
                revision = query.get("revision", [None])[0]
                if split == "bundle":
                    package = store.export_bundle(format, ratio, revision=revision)
                    return self._send(package, mime="application/zip", filename=f"dpo_{format}.zip")
                records = store.export(format, split, ratio, revision=revision)
                if not records:
                    raise ValidationError("当前范围内没有已确认的偏好对，请先标注并确认配对")
                if format == "llamafactory":
                    return self._send(records, filename=f"dpo_{format}_{split}.json")
                payload = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in records)
                return self._send(payload, mime="application/x-ndjson; charset=utf-8", filename=f"dpo_{format}_{split}.jsonl")
            match = re.fullmatch(r"/api/cases/([A-Za-z0-9_-]+)", path)
            if match:
                return self._send(store.get_case(match[1]))
            match = re.fullmatch(r"/api/cases/([A-Za-z0-9_-]+)/preview/([A-Za-z0-9_-]+)", path)
            if match:
                detail = store.get_case(match[1])
                candidate = next((item for item in detail["candidates"] if item["id"] == match[2]), None)
                if candidate is None:
                    raise NotFound("候选回答不存在")
                situation = {}
                context = detail.get("context")
                if context and context.get("snapshot_id"):
                    situation = store.get_snapshot(context["snapshot_id"])["snapshot"]["situation"]
                else:
                    try:
                        prompt = json.loads(detail["case"]["prompt"])
                        if isinstance(prompt, dict):
                            if isinstance(prompt.get("situation"), dict):
                                situation = prompt["situation"]
                            elif isinstance(prompt.get("own_units"), list):
                                units = {"own": prompt["own_units"]}
                                friendly = prompt.get("friendly_context")
                                if isinstance(friendly, dict):
                                    units.update({key: value for key, value in friendly.items()
                                                  if isinstance(value, list)})
                                situation = {"units": units, "contacts": prompt.get("contacts", {})}
                            else:
                                situation = prompt
                    except ValueError:
                        pass
                analysis_format = (detail.get("context") or {}).get("analysis_output_format")
                preview = (build_analysis_text_map(candidate["content"], situation)
                           if analysis_format == "text" else
                           build_review_map(candidate["content"], situation))
                if analysis_format == "json":
                    try:
                        validate_analysis_json(candidate["content"], detail["case"]["prompt"])
                    except AnalysisError as exc:
                        preview["schema_valid"] = False
                        preview["warnings"].insert(0, str(exc))
                    else:
                        preview["schema_valid"] = True
                    preview["analysis_output_format"] = "json"
                return self._send(preview)
            match = re.fullmatch(r"/api/snapshots/([A-Za-z0-9_-]+)", path)
            if match:
                return self._send(store.get_snapshot(match[1]))
            match = re.fullmatch(r"/api/jobs/([A-Za-z0-9_-]+)", path)
            if match:
                return self._send(self.server.manager.get(match[1]))
        elif method == "POST":
            data = self._body()
            if path == "/api/cases":
                return self._send(store.create_case(data), 201)
            if path == "/api/snapshots":
                data["source"] = "manual"
                return self._send(store.add_snapshot(data), 201)
            if path == "/api/templates":
                result = store.save_template(data)
                return self._send({**result, "templates": store.list_templates()})
            if path == "/api/middleware/config":
                return self._send({"middleware": store.save_middleware_config(data)})
            if path == "/api/middleware/capture":
                initial_only = data.get("initial_only", True)
                if not isinstance(initial_only, bool):
                    raise ValidationError("initial_only 必须是布尔值")
                capture = capture_initial_situation if initial_only else capture_situation
                snapshot = capture(store.get_middleware_config())
                if "generalization_group" in data:
                    snapshot["generalization_group"] = data["generalization_group"]
                return self._send(store.add_snapshot(snapshot), 201)
            match = re.fullmatch(r"/api/snapshots/([A-Za-z0-9_-]+)/analysis-case", path)
            if match:
                return self._send(store.create_analysis_case(match[1], data), 201)
            match = re.fullmatch(r"/api/snapshots/([A-Za-z0-9_-]+)/demo-joint-case", path)
            if match:
                snapshot = store.get_snapshot(match[1])["snapshot"]
                instruction = data.get("instruction", "")
                built = build_demo_joint_input(snapshot, DEFAULT_DEMO_ROOT, instruction,
                    api_base=store.get_middleware_config()["api_base"], timeout=90)
                messages = built["prompt"]
                return self._send(store.create_demo_joint_case(
                    match[1], data.get("template_id"), instruction,
                    built["system_prompt"], messages[1]["content"],
                    title=data.get("title", ""), tags=data.get("tags", [])), 201)
            if path == "/api/import":
                return self._send(store.import_items(data.get("items")), 201)
            if path == "/api/import/demo-trace":
                from_end = data.get("from_end", True)
                if not isinstance(from_end, bool):
                    raise ValidationError("from_end 必须是布尔值")
                scanned = scan_demo_trace(DEFAULT_DEMO_TRACE, from_end=from_end)
                imported = store.import_demo_trace_items(scanned["items"])
                return self._send({**imported, "skipped": scanned["skipped"],
                                   "truncated": scanned["truncated"],
                                   "scanned_events": scanned["scanned_events"],
                                   "latest_case_id": imported["case_ids"][-1] if imported["case_ids"] else ""}, 201)
            if path == "/api/providers":
                provider = store.save_provider(data)
                return self._send({"providers": store.list_providers(), "provider": provider})
            match = re.fullmatch(r"/api/cases/([A-Za-z0-9_-]+)/(candidates|pairs|generate)", path)
            if match:
                case_id, action = match.groups()
                if action == "candidates":
                    # Public/manual requests cannot forge cloud provenance.
                    manual = {k: v for k, v in data.items() if k in ("content", "model", "label", "note")}
                    manual["source"] = "manual"
                    return self._send(store.add_candidate(case_id, manual), 201)
                if action == "pairs":
                    return self._send(store.add_pair(case_id, data), 201)
                return self._send(self.server.manager.start(case_id, data.get("provider_id"), data.get("count", 2)), 202)
        elif method == "PATCH":
            data = self._body()
            match = re.fullmatch(r"/api/(cases|candidates)/([A-Za-z0-9_-]+)", path)
            if match:
                fn = store.update_case if match[1] == "cases" else store.label_candidate
                return self._send(fn(match[2], data))
        elif method == "DELETE":
            match = re.fullmatch(r"/api/candidates/([A-Za-z0-9_-]+)", path)
            if match:
                return self._send(self.server.manager.delete_candidate(match[1]))
            match = re.fullmatch(r"/api/cases/([A-Za-z0-9_-]+)", path)
            if match:
                return self._send(self.server.manager.delete_case(match[1]))
            match = re.fullmatch(r"/api/(pairs|providers)/([A-Za-z0-9_-]+)", path)
            if match:
                if match[1] == "pairs":
                    return self._send(store.delete_pair(match[2]))
                store.delete_provider(match[2])
                return self._send({"providers": store.list_providers()})
        self._send({"error": "接口或文件不存在"}, 404)

    def _handle(self, method):
        try:
            self._route(method)
        except (NotFound, KeyError):
            self._send({"error": "记录不存在，请刷新后重试"}, 404)
        except (ActiveGenerationError, ReviewConflict) as exc:
            self._send({"error": str(exc)}, 409)
        except (ValidationError, ValueError) as exc:
            self._send({"error": str(exc)}, 400)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            pass
        except Exception as exc:
            print(f"DPO workbench request error: {type(exc).__name__}", flush=True)
            self._send({"error": "本地服务发生错误，请检查运行窗口及数据目录是否可写"}, 500)

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PATCH(self):
        self._handle("PATCH")

    def do_DELETE(self):
        self._handle("DELETE")


def create_server(data_dir, port=0):
    return WorkbenchServer(("127.0.0.1", port), Store(data_dir))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Local DPO preference data workbench")
    parser.add_argument("--port", type=int, default=8877)
    parser.add_argument("--data-dir", type=Path, default=Path(__file__).resolve().parent.parent / "runs" / "dpo_workbench")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("port must be between 0 and 65535")
    try:
        server = create_server(args.data_dir, args.port)
    except OSError as exc:
        # Windows can reserve a port range and reject bind with WSAEACCES even
        # when no process is listening. An OS-assigned loopback port still works.
        if exc.errno not in (13, 48, 98, 10013, 10048) and getattr(exc, "winerror", None) not in (10013, 10048):
            raise
        server = create_server(args.data_dir, 0)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"DPO Workbench: {url}\nData: {server.store.data_dir}\nPress Ctrl+C to stop.", flush=True)
    if not args.no_browser:
        threading.Timer(.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=.3)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
