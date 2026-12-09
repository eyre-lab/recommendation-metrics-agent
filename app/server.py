"""Loopback-only browser interface for the recommendation metrics agent."""
from __future__ import annotations

import argparse
from datetime import date, datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import threading
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
STATIC = Path(__file__).with_name("static")
MAX_BODY_BYTES = 16_384
MAX_QUESTION_CHARS = 1500
LOGGER = logging.getLogger(__name__)


def _json_default(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    raise TypeError(f"Unsupported JSON value: {type(value).__name__}")


def _public_source() -> dict:
    """Only load dataset provenance, never expose application configuration."""
    for path in (ROOT / "data" / "source.json", ROOT / "data" / "sources.json"):
        if path.is_file():
            try:
                source = json.loads(path.read_text(encoding="utf-8-sig"))
                return source if isinstance(source, dict) else {"sources": source}
            except (OSError, ValueError):
                LOGGER.warning("Could not load public dataset provenance")
    return {}


def create_server(host="127.0.0.1", port=8080, agent=None, config_path=None):
    """Construct an unstarted server; an injected agent permits isolated tests."""
    if host != "127.0.0.1":
        raise ValueError("The browser interface must bind to 127.0.0.1")
    if agent is None:
        from .agent import MetricsAgent
        agent = MetricsAgent(config_path=config_path)
    request_lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        server_version = "MetricsAgent"
        sys_version = ""
        protocol_version = "HTTP/1.0"

        def setup(self):
            super().setup()
            self.connection.settimeout(200)

        def _send(self, status, body, content_type):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status, data):
            body = json.dumps(data, ensure_ascii=False, default=_json_default).encode("utf-8")
            self._send(status, body, "application/json; charset=utf-8")

        def _allowed_host(self):
            host = self.headers.get("Host", "")
            port = self.server.server_address[1]
            return host in {f"127.0.0.1:{port}", f"localhost:{port}"}

        def _allowed_origin(self):
            origin = self.headers.get("Origin")
            if origin is None:
                return True
            port = self.server.server_address[1]
            return origin in {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}

        def do_GET(self):
            if not self._allowed_host():
                self._json(403, {"error": "仅允许本机访问。"})
                return
            path = urlsplit(self.path).path
            if path == "/api/health":
                self._json(200, {"status": "ok", "service": "recommendation-metrics-agent", "dataset": _public_source()})
                return
            routes = {
                "/": ("index.html", "text/html; charset=utf-8"),
                "/app.js": ("app.js", "text/javascript; charset=utf-8"),
                "/style.css": ("style.css", "text/css; charset=utf-8"),
            }
            if path not in routes:
                self._json(404, {"error": "未找到该页面。"})
                return
            name, content_type = routes[path]
            self._send(200, (STATIC / name).read_bytes(), content_type)

        def do_POST(self):
            if not self._allowed_host() or not self._allowed_origin():
                self._json(403, {"error": "仅允许本页面发起本机查询。"})
                return
            if urlsplit(self.path).path != "/api/ask":
                self._json(404, {"error": "未找到该接口。"})
                return
            if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
                self._json(415, {"error": "请求格式必须是 JSON。"})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if size <= 0 or size > MAX_BODY_BYTES:
                    self._json(413, {"error": "请求为空或超过 16 KB。"})
                    return
                payload = json.loads(self.rfile.read(size).decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("Expected a JSON object")
                question = payload.get("question")
                repair = payload.get("repair", True)
                if not isinstance(question, str) or not question.strip() or len(question) > MAX_QUESTION_CHARS:
                    self._json(400, {"error": "请输入 1 至 1500 字的问题。"})
                    return
                if not isinstance(repair, bool):
                    self._json(400, {"error": "repair 必须是布尔值。"})
                    return
            except (ValueError, UnicodeDecodeError):
                self._json(400, {"error": "无法读取请求，请检查 JSON 格式。"})
                return
            if not request_lock.acquire(blocking=False):
                self._json(429, {"error": "已有一个查询正在运行，请稍后再试。"})
                return
            try:
                result = agent.ask(question.strip(), repair=repair)
                self._json(200, result)
            except Exception:
                LOGGER.exception("Agent request failed")
                self._json(503, {"status": "unavailable", "message": "查询服务暂时不可用，请查看本机运行日志。", "rows": [], "columns": []})
            finally:
                request_lock.release()

        def log_message(self, fmt, *args):
            LOGGER.info("%s %s", self.address_string(), fmt % args)

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server


def serve(port=8080, config_path=None):
    server = create_server(port=port, config_path=config_path)
    print(f"推荐指标分析页面：http://127.0.0.1:{server.server_address[1]}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="启动本地推荐指标分析页面")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--config", default=None)
    options = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    serve(port=options.port, config_path=options.config)
