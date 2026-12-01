"""Vercel Python serverless entrypoint delegating /api/* routes to server.handle_api_request."""

import http.server
import json
import os
import sys
import urllib.parse

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from server import handle_api_request


class handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        route_override = qs.pop("__route", [None])[0]
        path = f"/api/{route_override.lstrip('/')}" if route_override else parsed.path

        api_res = handle_api_request(path, qs)
        if api_res is None:
            api_res = (404, {"error": f"Endpoint bulunamadı: {path}"})

        status, payload = api_res
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)
