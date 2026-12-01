"""Adapters and helpers for fetching Turkish on-duty pharmacy (nöbetçi eczane) data."""

from __future__ import annotations

import datetime as dt
import html
import http.cookiejar
import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
CHAMBERS_PATH = os.path.join(HERE, "chambers.json")
EDEVLET_URL = "https://www.turkiye.gov.tr/titck-nobetci-eczane-liste"
USER_AGENT = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
NOMINATIM_UA = "NobetciEczaneTR/1.0 (local-iphone-helper)"

# Turkey geographic bounding box for coordinate validation
TR_LAT_MIN, TR_LAT_MAX = 35.5, 42.5
TR_LNG_MIN, TR_LNG_MAX = 25.5, 45.2

_CACHE_LOCK = threading.Lock()
_PHARMACY_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_GEO_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_TTL_SEC = 600  # 10 minutes
_GEO_CACHE_TTL_SEC = 3600  # 1 hour

_TR_FOLD_TABLE = str.maketrans({
    "İ": "i",
    "I": "i",
    "ı": "i",
    "Ş": "s",
    "ş": "s",
    "Ğ": "g",
    "ğ": "g",
    "Ü": "u",
    "ü": "u",
    "Ö": "o",
    "ö": "o",
    "Ç": "c",
    "ç": "c",
})

_TURKEY_TZ = dt.timezone(dt.timedelta(hours=3))


def load_chambers() -> list[dict[str, Any]]:
    with open(CHAMBERS_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


CHAMBERS: list[dict[str, Any]] = load_chambers()


def normalize_tr(text: str) -> str:
    if not text:
        return ""
    folded = text.strip().translate(_TR_FOLD_TABLE).lower()
    return re.sub(r"\s+", " ", folded)


def find_chamber_by_province(name: str) -> dict[str, Any] | None:
    target = normalize_tr(name)
    if not target:
        return None
    # Clean common suffixes from geocoders like "İstanbul İli", "Ankara Province"
    target = re.sub(r"\b(ili|province|valiligi|merkez)\b", "", target).strip()
    aliases = {
        "icel": "mersin",
        "afyon": "afyonkarahisar",
        "maras": "kahramanmaras",
        "k.maras": "kahramanmaras",
        "urfa": "sanliurfa",
        "s.urfa": "sanliurfa",
        "antep": "gaziantep",
        "g.antep": "gaziantep",
        "izmit": "kocaeli",
        "adapazari": "sakarya",
        "antakya": "hatay",
        "iskenderun": "hatay",
    }
    target = aliases.get(target, target)
    for item in CHAMBERS:
        if normalize_tr(item["province"]) == target:
            return item
    for item in CHAMBERS:
        norm = normalize_tr(item["province"])
        if norm in target or target in norm:
            return item
    return None


def find_nearest_chamber_by_coords(lat: float, lng: float) -> dict[str, Any]:
    best = CHAMBERS[0]
    best_dist = float("inf")
    for item in CHAMBERS:
        clat, clng = item["center"]
        d = haversine_km(lat, lng, clat, clng)
        if d < best_dist:
            best_dist = d
            best = item
    return best


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0088
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def is_valid_tr_coords(lat: float | None, lng: float | None) -> bool:
    if lat is None or lng is None:
        return False
    return TR_LAT_MIN <= lat <= TR_LAT_MAX and TR_LNG_MIN <= lng <= TR_LNG_MAX


def _decode_bytes(raw: bytes, charset_hint: str | None = None) -> str:
    candidates = [charset_hint] if charset_hint else []
    candidates.extend(["utf-8", "windows-1254", "iso-8859-9", "latin-1"])
    for enc in candidates:
        if not enc:
            continue
        try:
            text = raw.decode(enc)
            # Check for replacement char if utf-8 didn't fail outright
            if enc == "utf-8" and "\ufffd" in text:
                continue
            return text
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def _http_get(url: str, timeout: int = 12, extra_headers: dict[str, str] | None = None) -> str:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
        "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.7",
    }
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        charset = resp.headers.get_content_charset()
        raw = resp.read()
        return _decode_bytes(raw, charset)


def _strip_tags(fragment: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", fragment, flags=re.I)
    text = re.sub(r"</(?:p|div|li|h[1-6]|tr|article)>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _clean_phone(raw: str) -> str:
    if not raw:
        return ""
    cleaned = html.unescape(raw).strip()
    cleaned = re.sub(r"^tel:", "", cleaned, flags=re.I).strip()
    digits = re.sub(r"\D", "", cleaned)
    if len(digits) == 10 and not digits.startswith("0"):
        digits = "0" + digits
    if len(digits) == 11 and digits.startswith("0"):
        return f"{digits[0:4]} {digits[4:7]} {digits[7:9]} {digits[9:11]}"
    return cleaned


def _tel_uri(phone: str) -> str:
    digits = re.sub(r"\D", "", phone)
    if len(digits) == 10 and not digits.startswith("0"):
        digits = "0" + digits
    return digits or phone


def _extract_coords_from_url(url_text: str) -> tuple[float | None, float | None]:
    unescaped = urllib.parse.unquote(html.unescape(url_text))
    patterns = [
        r"[?&](?:q|query|ll|daddr|saddr|center)=([-+]?\d{1,2}\.\d+)\s*,\s*([-+]?\d{1,2}\.\d+)",
        r"@([-+]?\d{1,2}\.\d+)\s*,\s*([-+]?\d{1,2}\.\d+)",
    ]
    for pat in patterns:
        m = re.search(pat, unescaped)
        if m:
            try:
                lat = float(m.group(1))
                lng = float(m.group(2))
                if is_valid_tr_coords(lat, lng):
                    return lat, lng
            except ValueError:
                pass
    return None, None


def _has_bot_protection(text: str) -> bool:
    low = text.lower()
    markers = [
        "cf-chl-bypass",
        "challenge-platform",
        "g-recaptcha",
        "h-captcha",
        "cf-turnstile",
        "just a moment...",
    ]
    return any(m in low for m in markers)


# ---------------------------------------------------------------------------
# Province / Chamber Adapters
# ---------------------------------------------------------------------------

def fetch_izmir(chamber: dict[str, Any]) -> dict[str, Any]:
    raw = _http_get("https://openapi.izmir.bel.tr/api/ibb/nobetcieczaneler", timeout=12)
    rows = json.loads(raw)
    pharmacies: list[dict[str, Any]] = []
    for row in rows:
        name = (row.get("Adi") or "").strip()
        if not name:
            continue
        try:
            lat = float(row.get("LokasyonX")) if row.get("LokasyonX") else None
            lng = float(row.get("LokasyonY")) if row.get("LokasyonY") else None
        except (TypeError, ValueError):
            lat, lng = None, None
        if not is_valid_tr_coords(lat, lng):
            lat, lng = None, None
        phone = _clean_phone(row.get("Telefon") or "")
        district = (row.get("Bolge") or "").strip()
        note = (row.get("BolgeAciklama") or "").strip()
        address = (row.get("Adres") or "").strip()
        if note and note.lower() not in address.lower():
            address = f"{address} ({note})" if address else note
        pharmacies.append({
            "name": name,
            "district": district,
            "address": address,
            "phone": phone,
            "tel": _tel_uri(phone),
            "lat": lat,
            "lng": lng,
            "hours": note if ("sonra" in note.lower() or ":" in note) else "",
        })
    return {
        "mode": "live",
        "pharmacies": pharmacies,
        "source_note": "İzmir Büyükşehir Belediyesi Açık Veri & İzmir Eczacı Odası verisi",
    }


def fetch_ankara(chamber: dict[str, Any]) -> dict[str, Any]:
    today_tr = dt.datetime.now(_TURKEY_TZ).strftime("%Y-%m-%d")
    url = f"https://www.aeo.org.tr/getPharmacies/{today_tr}"
    raw = _http_get(url, timeout=14, extra_headers={"Referer": "https://www.aeo.org.tr/nobetci-eczaneler"})
    payload = json.loads(raw)
    fragment = payload.get("html") or ""
    if not fragment:
        return {"mode": "official_link", "pharmacies": [], "source_note": "Ankara Eczacı Odası listesi şu an boş döndü."}

    pharmacies: list[dict[str, Any]] = []
    blocks = re.split(r'(?=<div\s+class="inline-box")', fragment)
    for blk in blocks:
        if 'class="inline-box"' not in blk:
            continue
        m_dist = re.search(r'data-district="([^"]*)"', blk)
        m_name = re.search(r"<h4[^>]*>(.*?)</h4>", blk, re.S)
        m_p = re.search(r"<p[^>]*>(.*?)</p>", blk, re.S)
        m_tel = re.search(r'href="tel:([^"]+)"', blk)
        m_map = re.search(r'href="(https?://[^"]*google\.com/maps[^"]*)"', blk)

        name = _strip_tags(m_name.group(1)) if m_name else ""
        if not name:
            m_attr_name = re.search(r'data-name="([^"]*)"', blk)
            name = html.unescape(m_attr_name.group(1)).strip() if m_attr_name else ""
            if name and "eczane" not in name.lower():
                name = f"{name} ECZANESİ"
        if not name:
            continue

        district = html.unescape(m_dist.group(1)).strip() if m_dist else ""
        phone = _clean_phone(m_tel.group(1) if m_tel else "")
        addr_text = ""
        if m_p:
            p_raw = m_p.group(1)
            # Remove embedded span phone from address text
            p_no_span = re.sub(r"<span[^>]*>.*?</span>", "", p_raw, flags=re.S)
            addr_text = _strip_tags(p_no_span).replace("\n", " — ")
            if not phone:
                m_span = re.search(r"<span[^>]*>(.*?)</span>", p_raw, re.S)
                if m_span:
                    phone = _clean_phone(_strip_tags(m_span.group(1)))

        lat, lng = _extract_coords_from_url(m_map.group(1)) if m_map else (None, None)
        pharmacies.append({
            "name": name,
            "district": district,
            "address": addr_text,
            "phone": phone,
            "tel": _tel_uri(phone),
            "lat": lat,
            "lng": lng,
            "hours": "",
        })

    return {
        "mode": "live" if pharmacies else "official_link",
        "pharmacies": pharmacies,
        "source_note": "2. Bölge Ankara Eczacı Odası resmi verisi",
    }


def _parse_nobetci_card_block(blk: str, fallback_district: str = "") -> dict[str, Any] | None:
    map_match = re.search(
        r'href=["\']([^"\']*(?:maps\.google\.com|google\.com/maps)[^"\']*)["\']',
        blk,
        re.I,
    )
    if not map_match:
        return None
    lat, lng = _extract_coords_from_url(map_match.group(1))
    if not is_valid_tr_coords(lat, lng):
        return None

    name = ""
    district = fallback_district

    # 1) Check heading tags: <h4><strong>NAME</strong> - DISTRICT</h4> or <h3>NAME</h3><h5>DISTRICT</h5>
    m_h4 = re.search(r"<h[34][^>]*>(.*?)</h[34]>", blk, re.S | re.I)
    if m_h4:
        h_text = _strip_tags(m_h4.group(1)).replace("\n", " ").strip()
        if " - " in h_text:
            left, right = h_text.split(" - ", 1)
            name = left.strip()
            if right.strip():
                district = right.strip()
        elif "eczane" in normalize_tr(h_text):
            name = h_text
        elif not district:
            district = h_text

    m_h5 = re.search(r"<h5[^>]*>(.*?)</h5>", blk, re.S | re.I)
    if m_h5 and not district:
        district = _strip_tags(m_h5.group(1)).strip()

    # 2) <font ...><strong>NAME ECZANESİ</strong></font> (e.g. Aydın)
    if not name:
        for st_raw in re.findall(r"<strong[^>]*>(.*?)</strong>", blk, re.S | re.I):
            cand = _strip_tags(st_raw).replace("\n", " ").strip()
            if cand and "eczane" in normalize_tr(cand) and "nöbet" not in cand.lower():
                name = cand
                break

    # 3) Antalya style: <a href="tel:...">NEFES ECZANESİ</a>
    if not name:
        for tel_link_text in re.findall(r'<a[^>]+href=["\']tel:[^"\']+["\'][^>]*>(.*?)</a>', blk, re.S | re.I):
            cand = _strip_tags(tel_link_text).strip()
            if cand and re.search(r"[A-Za-zÇĞİÖŞÜçğıöşü]{2,}", cand):
                name = cand
                break

    # 4) title="NAME Eczanesi Harita Konumu"
    if not name:
        m_title = re.search(r'title=["\']([^"\']*?Eczane[^"\']*?)["\']', blk, re.I)
        if m_title:
            cand = re.sub(r"\s*Eczanesi\s+Harita\s+Konumu.*$", "", m_title.group(1), flags=re.I).strip()
            if cand:
                name = cand

    if not name:
        m_strong = re.search(r"<strong[^>]*>(.*?)</strong>", blk, re.S | re.I)
        if m_strong:
            cand = _strip_tags(m_strong.group(1)).strip()
            if cand and "nöbet" not in cand.lower():
                name = cand

    if not name:
        return None

    # Clean repeated suffix like "KEREM ECZANESİ Eczanesi"
    name = re.sub(r"\s+", " ", name).strip()

    # Phone extraction
    phone = ""
    for raw_tel in re.findall(r'href=["\']tel:([^"\']+)["\']', blk, re.I):
        cleaned = _clean_phone(raw_tel)
        if len(re.sub(r"\D", "", cleaned)) >= 7:
            phone = cleaned
            break
    if not phone:
        plain = _strip_tags(blk)
        m_ph = re.search(r"\b0?\s*\(?\d{3}\)?[\s\-\.]*\d{3}[\s\-\.]*\d{2}[\s\-\.]*\d{2}\b", plain)
        if m_ph:
            phone = _clean_phone(m_ph.group(0))

    # Duty hours extraction
    hours = ""
    plain_lines = _strip_tags(blk).splitlines()
    for ln in plain_lines:
        if re.search(r"\d{2}:\d{2}\s*[-–]\s*\d{2}:\d{2}", ln) or "nöbetçidir" in ln.lower():
            hours = ln.strip()
            break

    # Address extraction: remove heading, phone, map boilerplate
    blk_clean = re.sub(r"<h[1-6][^>]*>.*?</h[1-6]>", " ", blk, flags=re.S | re.I)
    blk_clean = re.sub(r'<a[^>]+href=["\']tel:[^"\']+["\'][^>]*>.*?</a>', " ", blk_clean, flags=re.S | re.I)
    lines = _strip_tags(blk_clean).splitlines()
    filtered_lines: list[str] = []
    boilerplate_re = re.compile(
        r"(haritada görüntülemek|haritada goster|harita konumu?|haritada aç|konumu gör|navigasyona git|"
        r"nöbetçidir|eczanesi\s*-\s*|^[0()\-\s\d/]{7,}$)",
        re.I,
    )
    for ln in lines:
        ln_s = ln.strip(" -–/")
        if not ln_s:
            continue
        if normalize_tr(ln_s) == normalize_tr(name) or normalize_tr(ln_s) == normalize_tr(district):
            continue
        if boilerplate_re.search(ln_s):
            continue
        filtered_lines.append(ln_s)

    address = " — ".join(filtered_lines[:3])

    return {
        "name": name,
        "district": district,
        "address": address,
        "phone": phone,
        "tel": _tel_uri(phone),
        "lat": lat,
        "lng": lng,
        "hours": hours,
    }


def parse_nobetci_maps_html(html_text: str) -> list[dict[str, Any]]:
    pharmacies: list[dict[str, Any]] = []
    seen: set[tuple[float, float, str]] = set()

    # Track section district headings like "SEYHAN BUGÜN NÖBETÇİ ECZANELER"
    card_markers = [
        r'(?=<div[^>]+class="[^"]*\bnobetci\b[^"]*")',
        r'(?=<div[^>]+class="[^"]*nobetciDiv[^"]*")',
        r'(?=<article[^>]+class="[^"]*nobet-card[^"]*")',
        r'(?=<div[^>]+class="[^"]*col-md-6[^"]*")',
    ]

    blocks: list[str] = []
    for pat in card_markers:
        parts = re.split(pat, html_text, flags=re.I)
        if len(parts) > 2:
            blocks = parts
            break

    if blocks:
        current_district = ""
        for blk in blocks:
            m_sec = re.search(r"<h[234][^>]*>\s*(?:<strong>)?([A-ZÇĞİÖŞÜ\s]+?)\s+BUGÜN\s+NÖBETÇİ", blk, re.I)
            parsed = _parse_nobetci_card_block(blk, fallback_district=current_district)
            if m_sec:
                current_district = m_sec.group(1).strip().title()
            if parsed:
                key = (round(parsed["lat"], 5), round(parsed["lng"], 5), normalize_tr(parsed["name"]))
                if key not in seen:
                    seen.add(key)
                    pharmacies.append(parsed)

    # Coordinate-anchor fallback in case chamber wraps cards in custom class names (e.g., Aydın, Manisa, Samsun)
    if not pharmacies:
        for m in re.finditer(
            r'href=["\']([^"\']*(?:maps\.google\.com|google\.com/maps)[^"\']*)["\']',
            html_text,
            re.I,
        ):
            start = max(0, m.start() - 1200)
            end = min(len(html_text), m.end() + 450)
            window = html_text[start:end]
            # Trim window to start after the previous card's map link if present
            prev_maps = list(re.finditer(r'(?:maps\.google\.com|google\.com/maps)', window[: m.start() - start], re.I))
            if prev_maps:
                cut = prev_maps[-1].end()
                window = window[cut:]
            parsed = _parse_nobetci_card_block(window)
            if parsed:
                key = (round(parsed["lat"], 5), round(parsed["lng"], 5), normalize_tr(parsed["name"]))
                if key not in seen:
                    seen.add(key)
                    pharmacies.append(parsed)

    return pharmacies


def fetch_nobetci_maps_html(chamber: dict[str, Any]) -> dict[str, Any]:
    html_text = _http_get(chamber["url"], timeout=14)
    if _has_bot_protection(html_text):
        return {
            "mode": "official_link",
            "pharmacies": [],
            "source_note": f"{chamber['chamber_name']} sayfası bot doğrulaması içerdiği için doğrudan resmi sayfa bağlantısı sunuluyor.",
        }
    pharmacies = parse_nobetci_maps_html(html_text)
    if not pharmacies:
        return {
            "mode": "official_link",
            "pharmacies": [],
            "source_note": f"{chamber['chamber_name']} sayfasından şu an otomatik liste ayrıştırılamadı; resmi sayfadan görüntüleyebilirsiniz.",
        }
    return {
        "mode": "live",
        "pharmacies": pharmacies,
        "source_note": f"{chamber['chamber_name']} resmi web sayfası",
    }


def fetch_istanbul(chamber: dict[str, Any], target_lat: float, target_lng: float, district_hint: str = "") -> dict[str, Any]:
    """Fetch Istanbul / Yalova chamber shell and attempt polite public web-gate call."""
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    base_url = "https://www.istanbuleczaciodasi.org.tr/nobetci-eczane/"
    req = urllib.request.Request(base_url, headers={"User-Agent": USER_AGENT})
    with opener.open(req, timeout=12) as resp:
        html_text = _decode_bytes(resp.read(), resp.headers.get_content_charset())

    m_boot = re.search(r'<script[^>]*id=["\']boot["\'][^>]*>(.*?)</script>', html_text, re.S)
    if not m_boot:
        return {
            "mode": "official_link",
            "pharmacies": [],
            "source_note": "İstanbul Eczacı Odası resmi sayfasına yönlendirme",
        }
    boot = json.loads(m_boot.group(1))
    token = boot.get("token", "")
    districts = boot.get("districts", [])

    # Match user's district from boot list, or fall back to district GET call
    matched_district = None
    if district_hint:
        dh = normalize_tr(district_hint)
        for d in districts:
            if normalize_tr(d.get("ilceAd", "")) == dh:
                matched_district = d
                break

    pharmacies: list[dict[str, Any]] = []
    if token and matched_district:
        try:
            gate_url = f"https://www.istanbuleczaciodasi.org.tr/api/nobetci-eczane-web/?action=district&id={matched_district['ilceId']}"
            req_api = urllib.request.Request(
                gate_url,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": "application/json",
                    "X-Web-Token": token,
                    "Referer": base_url,
                },
            )
            with opener.open(req_api, timeout=10) as api_resp:
                api_json = json.loads(api_resp.read().decode("utf-8", "ignore"))
                rows = api_json.get("data", {}).get("pharmacies") or api_json.get("data") or []
                if isinstance(rows, list):
                    for r in rows:
                        if not isinstance(r, dict):
                            continue
                        lat = r.get("lat") or r.get("enlem")
                        lng = r.get("lng") or r.get("boylam")
                        try:
                            lat_f = float(lat) if lat is not None else None
                            lng_f = float(lng) if lng is not None else None
                        except (TypeError, ValueError):
                            lat_f, lng_f = None, None
                        pharmacies.append({
                            "name": (r.get("eczaneAd") or r.get("ad") or r.get("name") or "").strip(),
                            "district": matched_district.get("ilceAd", ""),
                            "address": (r.get("adres") or r.get("address") or "").strip(),
                            "phone": _clean_phone(r.get("tel") or r.get("telefon") or ""),
                            "tel": _tel_uri(r.get("tel") or r.get("telefon") or ""),
                            "lat": lat_f if is_valid_tr_coords(lat_f, lng_f) else None,
                            "lng": lng_f if is_valid_tr_coords(lat_f, lng_f) else None,
                            "hours": (r.get("nobetNot") or "").strip(),
                        })
        except Exception:
            pharmacies = []

    if pharmacies:
        return {
            "mode": "live",
            "pharmacies": pharmacies,
            "source_note": "1. Bölge İstanbul Eczacı Odası resmi verisi",
        }

    return {
        "mode": "official_link",
        "pharmacies": [],
        "districts": [d.get("ilceAd") for d in districts if d.get("ilceAd")],
        "source_note": (
            "İstanbul Eczacı Odası nöbetçi listesi tarayıcı oturumu doğrulaması istediği için "
            "aşağıdaki resmi sayfayı tek dokunuşla açabilirsiniz."
        ),
    }


def fetch_konya(chamber: dict[str, Any]) -> dict[str, Any]:
    html_text = _http_get(chamber["url"], timeout=12)
    pharmacies: list[dict[str, Any]] = []
    for m in re.finditer(r"<article[^>]*data-kart[^>]*>", html_text, re.I):
        tag = m.group(0)
        ad_m = re.search(r'data-ad="([^"]*)"', tag)
        bolge_m = re.search(r'data-bolge="([^"]*)"', tag)
        name = html.unescape(ad_m.group(1)).strip() if ad_m else ""
        if name and "eczane" not in name.lower():
            name = f"{name} ECZANESİ"
        district = html.unescape(bolge_m.group(1)).strip() if bolge_m else ""
        if name:
            pharmacies.append({
                "name": name,
                "district": district,
                "address": "Adres ve telefon detayı için Konya Eczacı Odası sayfasını açın",
                "phone": "",
                "tel": "",
                "lat": None,
                "lng": None,
                "hours": "",
            })
    return {
        "mode": "partial" if pharmacies else "official_link",
        "pharmacies": pharmacies,
        "source_note": "5. Bölge Konya Eczacı Odası (isim & bölge listesi — tam harita/telefon için resmi sayfa bağlantısı mevcut)",
    }


# ---------------------------------------------------------------------------
# Geocoding (Nominatim OpenStreetMap)
# ---------------------------------------------------------------------------

def reverse_geocode(lat: float, lng: float) -> dict[str, str]:
    key = f"rev:{round(lat, 3)},{round(lng, 3)}"
    now = time.time()
    with _CACHE_LOCK:
        cached = _GEO_CACHE.get(key)
        if cached and now - cached[0] < _GEO_CACHE_TTL_SEC:
            return cached[1]

    url = (
        f"https://nominatim.openstreetmap.org/reverse?format=jsonv2"
        f"&lat={lat}&lon={lng}&zoom=14&addressdetails=1&accept-language=tr"
    )
    result = {"province": "", "district": "", "label": ""}
    try:
        raw = _http_get(url, timeout=8, extra_headers={"User-Agent": NOMINATIM_UA})
        data = json.loads(raw)
        addr = data.get("address") or {}
        province = addr.get("province") or addr.get("state") or ""
        if not province and addr.get("city"):
            # In Turkey, metropolitan cities sometimes appear as city
            province = addr.get("city", "")
        district = (
            addr.get("town")
            or addr.get("city_district")
            or addr.get("district")
            or addr.get("county")
            or addr.get("suburb")
            or ""
        )
        suburb = addr.get("suburb") or addr.get("neighbourhood") or addr.get("quarter") or ""
        parts = [p for p in [suburb, district, province] if p]
        result = {
            "province": province,
            "district": district,
            "label": ", ".join(dict.fromkeys(parts)),
        }
    except Exception:
        pass

    with _CACHE_LOCK:
        _GEO_CACHE[key] = (now, result)
    return result


def search_location(query: str) -> list[dict[str, Any]]:
    q_clean = query.strip()
    if not q_clean:
        return []
    key = f"search:{normalize_tr(q_clean)}"
    now = time.time()
    with _CACHE_LOCK:
        cached = _GEO_CACHE.get(key)
        if cached and now - cached[0] < _GEO_CACHE_TTL_SEC:
            return cached[1]

    encoded = urllib.parse.urlencode({
        "q": q_clean,
        "format": "jsonv2",
        "countrycodes": "tr",
        "addressdetails": 1,
        "limit": 6,
        "accept-language": "tr",
    })
    url = f"https://nominatim.openstreetmap.org/search?{encoded}"
    results: list[dict[str, Any]] = []
    try:
        raw = _http_get(url, timeout=8, extra_headers={"User-Agent": NOMINATIM_UA})
        rows = json.loads(raw)
        for row in rows:
            lat = float(row["lat"])
            lng = float(row["lon"])
            addr = row.get("address") or {}
            province = addr.get("province") or addr.get("state") or addr.get("city") or ""
            district = addr.get("town") or addr.get("city_district") or addr.get("district") or addr.get("county") or ""
            results.append({
                "label": row.get("display_name", q_clean),
                "lat": lat,
                "lng": lng,
                "province": province,
                "district": district,
            })
    except Exception:
        pass

    with _CACHE_LOCK:
        _GEO_CACHE[key] = (now, results)
    return results


# ---------------------------------------------------------------------------
# Unified Public Service
# ---------------------------------------------------------------------------

def get_nearby_pharmacies(
    lat: float | None = None,
    lng: float | None = None,
    province_name: str = "",
    district_hint: str = "",
    force_refresh: bool = False,
) -> dict[str, Any]:
    geo_info = {"province": province_name, "district": district_hint, "label": ""}

    if lat is not None and lng is not None and not province_name:
        geo_info = reverse_geocode(lat, lng)
        province_name = geo_info["province"]
        if not district_hint:
            district_hint = geo_info["district"]

    chamber = find_chamber_by_province(province_name)
    if chamber is None and lat is not None and lng is not None:
        chamber = find_nearest_chamber_by_coords(lat, lng)
    if chamber is None:
        chamber = find_chamber_by_province("Ankara") or CHAMBERS[0]

    ref_lat = lat if lat is not None else chamber["center"][0]
    ref_lng = lng if lng is not None else chamber["center"][1]

    cache_key = f"{chamber['plate']}:{chamber['adapter']}"
    if chamber["adapter"] == "istanbul_ieo" and district_hint:
        cache_key += f":{normalize_tr(district_hint)}"

    now = time.time()
    raw_result: dict[str, Any] | None = None
    if not force_refresh:
        with _CACHE_LOCK:
            cached = _PHARMACY_CACHE.get(cache_key)
            if cached and now - cached[0] < _CACHE_TTL_SEC:
                raw_result = cached[1]

    if raw_result is None:
        adapter = chamber["adapter"]
        try:
            if adapter == "izmir_openapi":
                raw_result = fetch_izmir(chamber)
            elif adapter == "ankara_aeo":
                raw_result = fetch_ankara(chamber)
            elif adapter == "nobetci_maps_html":
                raw_result = fetch_nobetci_maps_html(chamber)
            elif adapter == "istanbul_ieo":
                raw_result = fetch_istanbul(chamber, ref_lat, ref_lng, district_hint=district_hint)
            elif adapter == "konya_html":
                raw_result = fetch_konya(chamber)
            else:
                raw_result = {
                    "mode": "official_link",
                    "pharmacies": [],
                    "source_note": f"{chamber['chamber_name']} resmi sayfası üzerinden güncel nöbet listesine ulaşabilirsiniz.",
                }
        except Exception as exc:
            raw_result = {
                "mode": "official_link",
                "pharmacies": [],
                "source_note": f"Oda sunucusuna şu an erişilemedi ({type(exc).__name__}); resmi sayfayı doğrudan açabilirsiniz.",
            }

        with _CACHE_LOCK:
            _PHARMACY_CACHE[cache_key] = (now, raw_result)

    # Sort pharmacies by distance from reference coordinates (and district match fallback)
    norm_dist = normalize_tr(district_hint)
    enriched: list[dict[str, Any]] = []
    for p in raw_result.get("pharmacies", []):
        item = dict(p)
        plat, plng = item.get("lat"), item.get("lng")
        if is_valid_tr_coords(plat, plng):
            dist_km = haversine_km(ref_lat, ref_lng, float(plat), float(plng))
            item["distance_km"] = round(dist_km, 2)
            item["distance_label"] = f"{int(round(dist_km * 1000))} m" if dist_km < 1.0 else f"{dist_km:.1f} km"
        else:
            item["distance_km"] = None
            item["distance_label"] = ""
        enriched.append(item)

    def sort_key(x: dict[str, Any]) -> tuple[int, float, int, str]:
        has_coords = 0 if x["distance_km"] is not None else 1
        d_val = x["distance_km"] if x["distance_km"] is not None else 99999.0
        dist_match = 0 if (norm_dist and norm_dist in normalize_tr(x.get("district", ""))) else 1
        return (has_coords, d_val, dist_match, x.get("name", ""))

    enriched.sort(key=sort_key)

    return {
        "province": chamber["province"],
        "plate": chamber["plate"],
        "district": district_hint,
        "location_label": geo_info.get("label") or (f"{district_hint}, {chamber['province']}" if district_hint else chamber["province"]),
        "using_gps": lat is not None and lng is not None,
        "ref_lat": ref_lat,
        "ref_lng": ref_lng,
        "chamber_name": chamber["chamber_name"],
        "chamber_url": chamber["url"],
        "edevlet_url": EDEVLET_URL,
        "mode": raw_result.get("mode", "official_link"),
        "source_note": raw_result.get("source_note", ""),
        "districts": raw_result.get("districts", []),
        "count": len(enriched),
        "pharmacies": enriched,
        "updated_at": dt.datetime.now(_TURKEY_TZ).strftime("%d.%m.%Y %H:%M"),
    }
