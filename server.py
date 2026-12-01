"""Pure-Python HTTP/HTTPS server for the iPhone 13 mini Nöbetçi Eczane PWA."""

from __future__ import annotations

import http.server
import json
import mimetypes
import os
import socket
import ssl
import subprocess
import sys
import threading
import urllib.parse
from typing import Any

from scrapers import CHAMBERS, get_nearby_pharmacies, search_location

HERE = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(HERE, "public")
CERT_DIR = os.path.join(HERE, ".certs")

HTTP_PORT = int(os.environ.get("ECZANE_HTTP_PORT", "8765"))
HTTPS_PORT = int(os.environ.get("ECZANE_HTTPS_PORT", "8443"))


def get_lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    finally:
        s.close()
    return "127.0.0.1"


def ensure_local_tls_cert(lan_ip: str) -> tuple[str, str] | None:
    """Create a local self-signed cert with SAN for localhost + LAN IP so iOS Safari GPS works."""
    os.makedirs(CERT_DIR, exist_ok=True)
    cert_path = os.path.join(CERT_DIR, "local.crt")
    key_path = os.path.join(CERT_DIR, "local.key")
    ip_stamp = os.path.join(CERT_DIR, "lan_ip.txt")

    if os.path.exists(cert_path) and os.path.exists(key_path) and os.path.exists(ip_stamp):
        try:
            with open(ip_stamp, "r", encoding="utf-8") as f:
                if f.read().strip() == lan_ip:
                    return cert_path, key_path
        except OSError:
            pass

    san_items = ["DNS:localhost", "IP:127.0.0.1"]
    if lan_ip and lan_ip != "127.0.0.1":
        san_items.append(f"IP:{lan_ip}")
    san = ",".join(san_items)

    conf_path = os.path.join(CERT_DIR, "openssl.cnf")
    with open(conf_path, "w", encoding="utf-8") as f:
        f.write(
            "[req]\n"
            "default_bits = 2048\n"
            "prompt = no\n"
            "default_md = sha256\n"
            "distinguished_name = dn\n"
            "x509_extensions = v3_req\n\n"
            "[dn]\n"
            "CN = Nobetci Eczane Yerel\n\n"
            "[v3_req]\n"
            "basicConstraints = CA:FALSE\n"
            "keyUsage = digitalSignature, keyEncipherment\n"
            "extendedKeyUsage = serverAuth\n"
            f"subjectAltName = {san}\n"
        )

    try:
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-nodes",
                "-days",
                "365",
                "-newkey",
                "rsa:2048",
                "-keyout",
                key_path,
                "-out",
                cert_path,
                "-config",
                conf_path,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        with open(ip_stamp, "w", encoding="utf-8") as f:
            f.write(lan_ip)
        return cert_path, key_path
    except Exception:
        return None


def handle_api_request(path: str, qs: dict[str, list[str]]) -> tuple[int, Any] | None:
    """Handle /api/* JSON endpoints; returns (status_code, payload) or None for non-API paths."""
    if path == "/api/health":
        return 200, {"ok": True, "provinces": len(CHAMBERS)}

    if path == "/api/provinces":
        return 200, {"provinces": CHAMBERS}

    if path == "/api/geocode":
        q = (qs.get("q") or [""])[0]
        return 200, {"results": search_location(q)}

    if path == "/api/nearby":
        lat_s = (qs.get("lat") or [""])[0].strip()
        lng_s = (qs.get("lng") or [""])[0].strip()
        province = (qs.get("province") or [""])[0].strip()
        district = (qs.get("district") or [""])[0].strip()
        refresh = (qs.get("refresh") or ["0"])[0] == "1"

        lat: float | None = None
        lng: float | None = None
        if lat_s and lng_s:
            try:
                lat = float(lat_s)
                lng = float(lng_s)
            except ValueError:
                return 400, {"error": "Geçersiz enlem/boylam değeri."}

        data = get_nearby_pharmacies(
            lat=lat,
            lng=lng,
            province_name=province,
            district_hint=district,
            force_refresh=refresh,
        )
        return 200, data

    return None


class EczaneHandler(http.server.BaseHTTPRequestHandler):
    server_version = "NobetciEczane/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        # Clean concise log
        sys.stderr.write(f"[{self.address_string()}] {format % args}\n")

    def _send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _serve_file(self, rel_path: str) -> None:
        clean_rel = rel_path.lstrip("/") or "index.html"
        target = os.path.abspath(os.path.join(WEB_DIR, clean_rel))
        if not target.startswith(os.path.abspath(WEB_DIR)):
            self.send_error(403, "Forbidden")
            return
        if os.path.isdir(target):
            target = os.path.join(target, "index.html")
        if not os.path.isfile(target):
            self.send_error(404, "Not Found")
            return

        ctype, _ = mimetypes.guess_type(target)
        if target.endswith(".webmanifest"):
            ctype = "application/manifest+json"
        elif not ctype:
            ctype = "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/manifest+json", "image/svg+xml"):
            ctype += "; charset=utf-8"

        with open(target, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        api_res = handle_api_request(path, qs)
        if api_res is not None:
            status, payload = api_res
            self._send_json(payload, status=status)
            return

        self._serve_file(path)


class ReusableThreadingHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def run_servers() -> None:
    cloud_port = os.environ.get("PORT")
    if cloud_port:
        port = int(cloud_port)
        http_server = ReusableThreadingHTTPServer(("0.0.0.0", port), EczaneHandler)
        print(f"Nobetci Eczane cloud server listening on 0.0.0.0:{port}")
        try:
            http_server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            http_server.shutdown()
        return

    lan_ip = get_lan_ip()
    if _port_in_use(HTTP_PORT):
        print("=" * 62)
        print("  UYGULAMA ZATEN ÇALIŞIYOR!")
        print("=" * 62)
        print(f"  Mac üzerinden açmak için:   http://localhost:{HTTP_PORT}")
        print(f"  iPhone 13 mini (GPS ile):   https://{lan_ip}:{HTTPS_PORT}")
        print(f"  iPhone 13 mini (Alternatif): http://{lan_ip}:{HTTP_PORT}")
        print("=" * 62)
        return

    http_server = ReusableThreadingHTTPServer(("0.0.0.0", HTTP_PORT), EczaneHandler)

    https_server = None
    tls = ensure_local_tls_cert(lan_ip)
    if tls:
        cert_path, key_path = tls
        try:
            https_server = ReusableThreadingHTTPServer(("0.0.0.0", HTTPS_PORT), EczaneHandler)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(certfile=cert_path, keyfile=key_path)
            https_server.socket = ctx.wrap_socket(https_server.socket, server_side=True)
        except Exception as exc:
            https_server = None
            print(f"HTTPS başlatılamadı ({exc}), yalnızca HTTP çalışacak.")

    print("=" * 62)
    print("  NÖBETÇİ ECZANE UYGULAMASI HAZIR (iPhone 13 mini)")
    print("=" * 62)
    print(f"  Mac üzerinden açmak için:   http://localhost:{HTTP_PORT}")
    if https_server:
        print(f"  iPhone 13 mini (GPS ile):   https://{lan_ip}:{HTTPS_PORT}")
        print("  (iPhone'da ilk açılışta 'Ayrıntıları Göster -> Bu Web")
        print("   Sitesini Ziyaret Et' deyip Ana Ekrana ekleyebilirsiniz.)")
    print(f"  iPhone 13 mini (Alternatif): http://{lan_ip}:{HTTP_PORT}")
    print("-" * 62)
    print("  Durdurmak için bu pencereyi kapatın veya Ctrl+C yapın.")
    print("=" * 62)

    if https_server:
        t = threading.Thread(target=https_server.serve_forever, daemon=True)
        t.start()

    try:
        http_server.serve_forever()
    except KeyboardInterrupt:
        print("\nSunucu kapatılıyor...")
    finally:
        http_server.shutdown()
        if https_server:
            https_server.shutdown()


if __name__ == "__main__":
    run_servers()
