"""Disposable embedding/chat endpoint. Never deploy this deterministic model fixture."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"fixture ready")

    def do_POST(self):
        if self.path not in ("/v1/embeddings", "/v1/chat/completions"):
            self.send_error(404)
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/v1/embeddings":
            values = body["input"]
            if not isinstance(values, list):
                values = [values]
            data = {"object": "list", "model": body["model"], "usage": {"prompt_tokens": 0, "total_tokens": 0},
                    "data": [{"object": "embedding", "index": i, "embedding": [1.0] + [0.0] * 1023}
                             for i in range(len(values))]}
        else:
            answer = json.dumps({"answer":"Delivery takes two days.","source_numbers":[1]})
            data = {"id":"fixture", "object":"chat.completion", "created":0, "model":body["model"],
                    "choices":[{"index":0,"message":{"role":"assistant","content":answer},"finish_reason":"stop"}],
                    "usage":{"prompt_tokens":0,"completion_tokens":0,"total_tokens":0}}
        value = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(value)))
        self.end_headers()
        self.wfile.write(value)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
