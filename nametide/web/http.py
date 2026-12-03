from http.server import BaseHTTPRequestHandler
import json
import mimetypes
import sqlite3
import math
from urllib.parse import urlsplit

from nametide.canonical import MAX_DOCUMENT_BYTES, encode
from nametide.errors import Conflict, Missing, Rejected, object_value, require
from . import routes
from .paths import ASSETS, STATIC


def finite_number(value):
    number = float(value)
    require(math.isfinite(number), "JSON 数值必须有限")
    return number


def reject_constant(_):
    raise Rejected("JSON 数值必须有限")


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def send(self, status, body, content_type="application/json; charset=utf-8"):
        if not isinstance(body, bytes):
            body = encode(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def read_object(self):
        require(self.headers.get_content_type() == "application/json", "请求须使用 application/json")
        try:
            length = int(self.headers.get("Content-Length", "0"))
            require(0 < length <= MAX_DOCUMENT_BYTES, "JSON 请求体为空或超过 8 MiB")
            return object_value(json.loads(self.rfile.read(length).decode("utf-8"), parse_constant=reject_constant, parse_float=finite_number))
        except (UnicodeError, ValueError, RecursionError) as exc:
            if isinstance(exc, Rejected):
                raise
            raise Rejected("无法读取 JSON 请求体") from exc

    def handle_request(self, writing):
        try:
            port = self.server.server_port
            host = self.headers.get("Host", "").lower()
            require(host in {f"127.0.0.1:{port}", f"localhost:{port}"}, "仅接受本机工作台请求")
            origin = self.headers.get("Origin")
            require(origin is None or origin == "http://" + host, "拒绝其他来源的工作台请求")
            parts = urlsplit(self.path).path.strip("/").split("/")
            if parts[0] == "api":
                result = (routes.post(self.server.database, parts[1:], self.read_object()) if writing
                          else routes.get(self.server.database, parts[1:]))
                self.send(200, result)
            elif not writing and len(parts) == 1 and (parts[0] or "index.html") in ASSETS:
                asset = STATIC / (parts[0] or "index.html")
                content_type = mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
                self.send(200, asset.read_bytes(), content_type + "; charset=utf-8")
            else:
                raise Missing("未找到页面")
        except Missing as exc:
            self.send(404, {"error": str(exc)})
        except Conflict as exc:
            self.send(409, {"error": str(exc)})
        except (Rejected, UnicodeError, RecursionError) as exc:
            self.send(400, {"error": str(exc) if isinstance(exc, Rejected) else "无法处理该文本结构"})
        except sqlite3.OperationalError as exc:
            self.log_error("SQLite operation failed: %s", exc)
            self.send(503, {"error": "暂时无法访问演练库，请重试"})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return

    def do_GET(self):
        self.handle_request(False)

    def do_POST(self):
        self.handle_request(True)
