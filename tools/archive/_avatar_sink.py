# -*- coding: utf-8 -*-
"""临时：接收浏览器 canvas 裁好的头像 base64 并落盘。"""
import base64, json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer

OUT = sys.argv[1] if len(sys.argv) > 1 else r"D:\charactor_distill\local_gateway\tools\avatar.jpg"


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Allow-Methods", "POST,OPTIONS")

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        b64 = self.rfile.read(n).decode("ascii", "replace")
        raw = base64.b64decode(b64.split(",")[-1])
        with open(OUT, "wb") as f:
            f.write(raw)
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(str(len(raw)).encode())
        print("saved", len(raw), flush=True)


HTTPServer(("127.0.0.1", 8789), H).serve_forever()
