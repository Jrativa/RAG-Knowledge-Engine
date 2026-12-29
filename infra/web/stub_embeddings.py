"""A deterministic OpenAI-compatible embeddings endpoint for end-to-end tests.

It hashes words into a small vector so that the real ingestion worker can
index documents without a model download. Loopback only; not for real use.
"""

import hashlib
import json
import math
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DIMENSIONS = 8
MAX_BODY = 4 * 1024 * 1024


def embed(text: str) -> list[float]:
    vector = [1.0] + [0.0] * (DIMENSIONS - 1)
    for word in text.lower().split():
        digest = hashlib.sha256(word.encode()).digest()
        vector[digest[0] % DIMENSIONS] += 1.0
    norm = math.sqrt(sum(value * value for value in vector))
    return [value / norm for value in vector]


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        if self.path != "/v1/embeddings" or not 0 < length <= MAX_BODY:
            self.send_error(404 if self.path != "/v1/embeddings" else 413)
            return
        texts = json.loads(self.rfile.read(length))["input"]
        body = json.dumps(
            {"data": [{"index": i, "embedding": embed(t)} for i, t in enumerate(texts)]}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


if __name__ == "__main__":
    # An optional second argument binds a container interface for smoke tests.
    host = sys.argv[2] if len(sys.argv) > 2 else "127.0.0.1"
    ThreadingHTTPServer((host, int(sys.argv[1])), Handler).serve_forever()
