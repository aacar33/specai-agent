"""A small loopback JSON API used as an example product."""

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ITEMS = [
    {"sku": "A1", "name": "Bolt", "qty": 40},
    {"sku": "B2", "name": "Nut", "qty": 120},
    {"sku": "C3", "name": "Washer", "qty": 0},
]


def make_handler(fault):
    items = [dict(item, qty=39) if fault and item["sku"] == "A1" else item for item in ITEMS]
    by_sku = {item["sku"]: item for item in items}

    class Handler(BaseHTTPRequestHandler):
        def send_json(self, status, value):
            body = json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.partition("?")[0]
            if path == "/":
                self.send_json(200, {"endpoints": ["GET /items", "GET /items/{sku}"]})
            elif path == "/items":
                self.send_json(200, items)
            elif path.startswith("/items/") and path.count("/") == 2:
                item = by_sku.get(path.rsplit("/", 1)[1])
                self.send_json(200, item) if item else self.send_json(404, {"error": "not found"})
            else:
                self.send_json(404, {"error": "unknown endpoint"})

        def log_message(self, *args):
            pass

    return Handler


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=18080)
    parser.add_argument("--fault", action="store_true")
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(args.fault))
    print(f"serving on http://127.0.0.1:{args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
