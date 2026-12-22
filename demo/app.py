"""Tiny demo service with a /search endpoint whose cost is tunable.

WORK sets how much CPU each search burns; build two images with different
values to simulate a regression.
"""
import json
import os
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

WORK = int(os.environ.get("WORK", "20000"))
CATALOG = [f"item-{i} " + " ".join(["shoes", "laptop", "coffee", "desk lamp"][i % 4:]) for i in range(2000)]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/health":
            return self._send(200, {"ok": True})
        if url.path == "/search":
            q = parse_qs(url.query).get("q", [""])[0]
            acc = 0
            for i in range(WORK):
                acc = (acc * 31 + i) % 1000003
            hits = [c for c in CATALOG if q in c][:10]
            return self._send(200, {"q": q, "hits": hits, "acc": acc})
        self._send(404, {"error": "not found"})


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
