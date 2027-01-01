"""작업 보드와 sidekick.py가 쓰는 로컬 HTTP 서버. 토큰과 Host·Origin을 확인하고, 바뀐 상태를 SSE로 보낸다."""
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HUD = Path(__file__).with_name("hud.html")
MAX_BODY_BYTES = 1_048_576


def shutdown_soon(server, grace=0.6):
    """대기 중이던 wait 요청이 '종료됨' 응답을 받을 시간을 준 뒤 서버를 닫는다."""

    def run():
        time.sleep(grace)
        server.shutdown()

    threading.Thread(target=run, daemon=True).start()


def make_handler(runtime, server_ref, token, allow_inject=False):
    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, code, payload):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            if code == 413:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, html):
            body = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _check_request(self, is_post=False, allow_query_token=False, require_token=True):
            port = server_ref[0].server_address[1]
            allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
            host = (self.headers.get("Host") or "").strip().lower()
            if host not in allowed_hosts:
                self._send_json(403, {"error": "forbidden_host"})
                return False
            origin = (self.headers.get("Origin") or "").strip()
            if origin and origin not in {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}:
                self._send_json(403, {"error": "forbidden_origin"})
                return False
            if (self.headers.get("Sec-Fetch-Site") or "").strip().lower() == "cross-site":
                self._send_json(403, {"error": "forbidden_cross_site"})
                return False
            if require_token:
                auth = (self.headers.get("Authorization") or "").strip()
                provided = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
                if not provided and allow_query_token:
                    q = parse_qs(urlparse(self.path).query)
                    provided = q.get("token", [""])[0]
                if not provided or not secrets.compare_digest(provided, token):
                    self._send_json(403, {"error": "invalid_token"})
                    return False
            if is_post and self.headers.get("X-Call-Sidekick") != "1":
                self._send_json(403, {"error": "missing_csrf_header"})
                return False
            return True

        def _read_json(self):
            n = int(self.headers.get("Content-Length") or "0")
            if n > MAX_BODY_BYTES:
                self._send_json(413, {"error": "payload_too_large"})
                # 남은 본문을 잠깐 비운 뒤 닫아야 클라이언트가 연결 끊김 대신 413을 받는다
                try:
                    self.wfile.flush()
                    self.connection.settimeout(0.3)
                    left = min(n, 8 * MAX_BODY_BYTES)
                    while left > 0:
                        chunk = self.rfile.read1(min(left, 65536))
                        if not chunk:
                            break
                        left -= len(chunk)
                except OSError:
                    pass
                return None
            return json.loads(self.raw_body.decode("utf-8")) if n else {}

        def log_message(self, fmt, *args):
            pass

        def _stream_sse(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            last_rev = -1
            try:
                while not runtime.stopping:
                    with runtime.cond:
                        if runtime.state_rev == last_rev:
                            runtime.cond.wait(0.5)
                        rev = runtime.state_rev
                    if runtime.stopping:
                        break
                    if rev != last_rev:
                        last_rev = rev
                        data = json.dumps(runtime.status(include_full=True), ensure_ascii=False)
                        self.wfile.write(f"data: {data}\n\n".encode("utf-8"))
                    else:
                        self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                return

        def do_GET(self):
            u = urlparse(self.path)
            if u.path == "/health":
                if not self._check_request(is_post=False, require_token=False):
                    return
                return self._send_json(200, {"ok": True})
            allow_q = u.path in ("/", "/hud", "/events")
            if not self._check_request(is_post=False, allow_query_token=allow_q, require_token=True):
                return
            if u.path in ("/", "/hud"):
                return self._send_html(HUD.read_text("utf-8"))
            if u.path == "/events":
                return self._stream_sse()
            if u.path == "/status":
                q = parse_qs(u.query)
                meters_only = q.get("meters", ["0"])[0] == "1"
                return self._send_json(200, runtime.status(include_full=not meters_only))
            if u.path == "/state":
                return self._send_json(200, runtime.status(include_full=True)["memory"])
            if u.path == "/context":
                return self._send_json(200, runtime.compact_context())
            if u.path == "/wait":
                q = parse_qs(u.query)
                after = int(q.get("after", ["0"])[0])
                timeout = float(q.get("timeout", ["1500"])[0])
                debounce = float(q.get("debounce", ["1.2"])[0])
                raw = q.get("raw", ["0"])[0] in ("1", "true", "yes")
                return self._send_json(200, runtime.wait(after=after, timeout=timeout, debounce=debounce, raw=raw))
            return self._send_json(404, {"error": "not_found"})

        def do_POST(self):
            # 거절할 때도 본문을 먼저 읽는다. 읽지 않고 닫으면 Windows에서 응답 대신 연결 끊김(10054)이 난다.
            n = int(self.headers.get("Content-Length") or "0")
            self.raw_body = self.rfile.read(n) if 0 < n <= MAX_BODY_BYTES else b""
            if not self._check_request(is_post=True, allow_query_token=False, require_token=True):
                return
            u = urlparse(self.path)
            if u.path == "/stop":
                runtime.stop()
                self._send_json(200, {"ok": True})
                shutdown_soon(server_ref[0])
                return
            if u.path == "/pause":
                return self._send_json(200, {"ok": True, "paused": runtime.set_paused(True)})
            if u.path == "/resume":
                return self._send_json(200, {"ok": True, "paused": runtime.set_paused(False)})
            if u.path == "/flush":
                return self._send_json(200, {"ok": True, "seq": runtime.flush()})
            data = self._read_json()
            if data is None:
                return
            if u.path == "/memory":
                return self._send_json(200, {"ok": True, "memory": runtime.update_memory(data.get("op", ""), data)})
            if u.path == "/card/start":
                return self._send_json(200, {"ok": True, "card": runtime.card_start(data)})
            if u.path == "/card/update":
                code, res = runtime.card_update(data)
                return self._send_json(code, res)
            if u.path == "/card/brief":
                code, res = runtime.card_brief(str(data.get("id", "")).strip())
                return self._send_json(code, res)
            if u.path == "/card/cancel":
                code, res = runtime.card_cancel(str(data.get("id", "")).strip())
                return self._send_json(code, res)
            if u.path == "/lease/acquire":
                code, res = runtime.lease_acquire(
                    data.get("holder", "worker"),
                    data.get("card_id", ""),
                    data.get("ttl", 120.0),
                    data.get("wait", 30.0),
                )
                return self._send_json(code, res)
            if u.path == "/lease/release":
                res = runtime.lease_release(data.get("lease_id", ""), bool(data.get("force", False)))
                return self._send_json(200, res)
            if u.path == "/inject" and allow_inject:
                seq = runtime.push(data.get("who", "상대"), data.get("text", ""), bool(data.get("again", False)))
                return self._send_json(200, {"ok": True, "seq": seq})
            return self._send_json(404, {"error": "not_found"})

    return Handler
