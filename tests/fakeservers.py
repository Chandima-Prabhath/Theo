"""Tiny in-process HTTP servers that imitate Ollama and the Phonon OpenAI server."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

WAV = b"RIFF$\x00\x00\x00WAVEfmt " + b"\x00" * 32


class Server:
    def __init__(self, handler_cls):
        self.httpd = HTTPServer(("127.0.0.1", 0), handler_cls)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"
        self.requests: list[dict] = []
        self.httpd.owner = self
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()


def make(handler):
    srv = Server(handler)
    return srv


class OllamaHandler(BaseHTTPRequestHandler):
    mode = "ok"  # ok | tools | notools | down

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/api/tags":
            self._send(200, {"models": [{"name": "qwen2.5:3b"}]})
        else:
            self._send(404, {})

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        self.server.owner.requests.append(body)
        mode = self.server.mode
        if mode == "down":
            return self._send(503, {"error": "overloaded"})
        if body.get("tools") and mode == "notools":
            return self._send(400, {"error": {"message": "registry.ollama.ai/x does not support tools"}})
        if body.get("tools") and mode == "tools":
            return self._send(200, {"choices": [{"finish_reason": "tool_calls", "message": {
                "content": "", "tool_calls": [{"function": {"name": "get_current_time", "arguments": {"tz": "x"}}}]}}]})
        if body.get("stream"):  # real Ollama answers server-sent events when asked to stream
            events = [
                {"choices": [{"delta": {"content": "<think>hmm</think>It is "}}]},
                {"choices": [{"delta": {"content": "noon."}, "finish_reason": "stop"}]},
            ]
            raw = "".join(f"data: {json.dumps(e)}\n\n" for e in events).encode() + b"data: [DONE]\n\n"
            return self._send(200, raw, "text/event-stream")
        self._send(200, {"choices": [{"finish_reason": "stop", "message": {
            "content": "<think>hmm</think>It is noon."}}], "usage": {"total_tokens": 5}})


class PhononHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        raw = json.dumps({"voices": [{"id": "Zoey"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        self.server.owner.requests.append(json.loads(self.rfile.read(n) or b"{}"))
        if getattr(self.server, "fail", False):
            self.send_response(500)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(WAV)))
        self.end_headers()
        self.wfile.write(WAV)
