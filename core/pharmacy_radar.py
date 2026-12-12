# -*- coding: utf-8 -*-
"""
JALE v8.9 - Anlık Konum Tabanlı Nöbetçi Eczane Radarı (https://www.eczaneler.gen.tr/)
Öncelik sırası:
  1) Windows Konum Servisi (PowerShell GeoCoordinateWatcher -> Nominatim reverse geocode)
  2) IP Konumu (ip-api.com)
  3) config.json varsayılan konumu (v8_modules.city / v8_modules.district)
Veri Kaynağı:
  - Doğrudan https://www.eczaneler.gen.tr/ (nobetci-{il}-{ilce} ve nobetci-{il})
  - Aktif nöbet sekmesini (tab-pane show active / nav-bugun / nav-dun) otomatik algılar.
"""

import gzip
import html as html_lib
import json
import re
import ssl
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zlib
from typing import List, Optional, Tuple


BASE_SOURCE_URL = "https://www.eczaneler.gen.tr"
_TR_MAP = str.maketrans("çğıöşüÇĞİÖŞÜİ", "cgiosuCGIOSUI")


def _url_slug(text: str) -> str:
    """Türkçe şehir/ilçe adını eczaneler.gen.tr URL slug formatına çevirir."""
    cleaned = (text or "").translate(_TR_MAP).lower().strip()
    cleaned = unicodedata.normalize("NFKD", cleaned).encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"\b(ili|ilcesi|ilce|merkez|province|district|belediyesi)\b", "", cleaned)
    return re.sub(r"[^a-z0-9]+", "-", cleaned).strip("-")


def _extract_active_eczaneler_section(raw_html: str) -> str:
    """eczaneler.gen.tr sayfasındaki aktif nöbetçi sekmesini (gece/gündüz) seçer."""
    if not raw_html:
        return ""

    # 1) Aktif sekme (tab-pane ... show active) — gece yarısı sonrası nav-dun, gündüz nav-bugun aktif olur
    pane_splits = re.split(r"""(?=<div[^>]*class=["'][^"']*tab-pane[^"']*["'])""", raw_html, flags=re.I)
    for pane in pane_splits[1:]:
        head = pane[:240]
        if re.search(r"""class=["'][^"']*tab-pane[^"']*\bactive\b[^"']*["']""", head, flags=re.I):
            if re.search(r"""class=["'][^"']*isim[^"']*["']""", pane, flags=re.I):
                return pane

    # 2) nav-bugun sekmesi
    m_today = re.search(
        r"""id=["']nav-bugun["'][^>]*>(.*?)(?:id=["']nav-(?:yarin|dun)["']|</section>|$)""",
        raw_html,
        flags=re.S | re.I,
    )
    if m_today and re.search(r"""class=["'][^"']*isim[^"']*["']""", m_today.group(1), flags=re.I):
        return m_today.group(1)

    # 3) nav-dun sekmesi (sabaha kadar nöbetçiler)
    m_yest = re.search(
        r"""id=["']nav-dun["'][^>]*>(.*?)(?:id=["']nav-(?:bugun|yarin)["']|</section>|$)""",
        raw_html,
        flags=re.S | re.I,
    )
    if m_yest and re.search(r"""class=["'][^"']*isim[^"']*["']""", m_yest.group(1), flags=re.I):
        return m_yest.group(1)

    return raw_html


def parse_eczaneler_gen_tr_html(raw_html: str, max_items: int = 8) -> List[dict]:
    """https://www.eczaneler.gen.tr/ HTML içeriğinden nöbetçi eczane adı, adres, telefon ve detay linkini çıkarır."""
    section = _extract_active_eczaneler_section(raw_html)
    if not section:
        return []

    pharmacies: List[dict] = []
    blocks = re.split(r"""(?=<span[^>]*class=["'][^"']*isim[^"']*["'])""", section, flags=re.I)

    for blk in blocks[1:]:
        m_name = re.search(
            r"""<span[^>]*class=["'][^"']*isim[^"']*["'][^>]*>(.*?)</span>""",
            blk,
            flags=re.S | re.I,
        )
        if not m_name:
            continue
        name = html_lib.unescape(re.sub(r"<[^>]+>", "", m_name.group(1))).strip()
        if not name:
            continue

        # Telefon (eczaneler.gen.tr formatı: 0 (266) 614-32-10 veya tel: linki)
        m_phone = re.search(
            r"""(?:href=["']tel:\s*([^"']+)["'])|(0\s*\(?\d{3}\)?[\s\-]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2})""",
            blk,
            flags=re.I,
        )
        phone = ""
        if m_phone:
            phone = re.sub(r"\s+", " ", (m_phone.group(1) or m_phone.group(2) or "")).strip()

        # Adres: önce col-lg-6 bloğundan dene, yoksa temiz metinden çıkar
        address = ""
        m_addr_col = re.search(
            r"""<div[^>]*class=["'][^"']*col-lg-6[^"']*["'][^>]*>(.*?)</div>""",
            blk,
            flags=re.S | re.I,
        )
        if m_addr_col:
            raw_addr = re.sub(r"<br\s*/?>", " ", m_addr_col.group(1), flags=re.I)
            raw_addr = re.sub(r"<[^>]+>", " ", raw_addr)
            address = re.sub(r"\s+", " ", html_lib.unescape(raw_addr)).strip(" ,|-")

        if not address:
            clean_blk = html_lib.unescape(re.sub(r"<script.*?</script>|<style.*?</style>", " ", blk, flags=re.S | re.I))
            clean_blk = re.sub(r"<[^>]+>", " | ", clean_blk)
            clean_blk = re.sub(r"\s+", " ", clean_blk).strip()
            parts = [p.strip() for p in clean_blk.split("|") if p.strip()]
            addr_candidates = []
            for p in parts[1:8]:
                pl = p.lower()
                if any(skip in pl for skip in ("harita", "yol tarifi", "nöbetçi", "nobetci", "güncel", "yorum", "tüm ")):
                    continue
                if phone and phone.replace(" ", "") in p.replace(" ", ""):
                    continue
                if len(p) >= 8:
                    addr_candidates.append(p)
            address = ", ".join(addr_candidates[:2])

        # Detay / eczane linki varsa al
        detail_url = ""
        m_href = re.search(r"""href=["'](/eczane/[^"']+)["']""", blk, flags=re.I)
        if m_href:
            detail_url = f"{BASE_SOURCE_URL}{m_href.group(1)}"

        if not any(x["name"].lower() == name.lower() for x in pharmacies):
            pharmacies.append({
                "name": name,
                "address": address,
                "phone": phone,
                "detail_url": detail_url,
            })
        if len(pharmacies) >= max_items:
            break

    return pharmacies


class PharmacyRadar:
    """PC'nin anlık konumundaki nöbetçi eczaneleri https://www.eczaneler.gen.tr/ üzerinden çeker."""

    def __init__(
        self,
        config: Optional[dict] = None,
        cache_ttl_sec: Optional[int] = None,
        fallback_city: Optional[str] = None,
        fallback_district: Optional[str] = None,
    ):
        cfg = config or {}
        v8 = cfg.get("v8_modules", {}) if isinstance(cfg, dict) else {}
        self.source_base_url = str(v8.get("pharmacy_source_url", BASE_SOURCE_URL)).rstrip("/") or BASE_SOURCE_URL
        self.cache_ttl_sec = int(cache_ttl_sec if cache_ttl_sec is not None else v8.get("pharmacy_cache_ttl", 1800))
        self.http_timeout = int(v8.get("http_timeout", 8))
        self.fallback_city = str(fallback_city or v8.get("city", "Balıkesir")).strip() or "Balıkesir"
        self.fallback_district = str(fallback_district or v8.get("district", "Bigadiç")).strip() or "Bigadiç"
        self._lock = threading.Lock()
        self._cache: Optional[dict] = None
        self._last_fetch: float = 0.0

    def _http_get_text(self, url: str, timeout: Optional[int] = None, headers: Optional[dict] = None) -> str:
        req_headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
            "Accept-Encoding": "gzip, deflate",
            "Referer": f"{self.source_base_url}/",
            "Connection": "close",
        }
        if headers:
            req_headers.update(headers)

        req = urllib.request.Request(url, headers=req_headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.http_timeout) as resp:
                raw_bytes = resp.read()
                encoding = (resp.headers.get("Content-Encoding") or "").lower()
        except ssl.SSLError:
            ctx = ssl._create_unverified_context()
            with urllib.request.urlopen(req, timeout=timeout or self.http_timeout, context=ctx) as resp:
                raw_bytes = resp.read()
                encoding = (resp.headers.get("Content-Encoding") or "").lower()

        if "gzip" in encoding:
            try:
                raw_bytes = gzip.decompress(raw_bytes)
            except OSError:
                pass
        elif "deflate" in encoding:
            try:
                raw_bytes = zlib.decompress(raw_bytes)
            except zlib.error:
                pass

        return raw_bytes.decode("utf-8", errors="ignore")

    def _get_windows_coordinates(self, timeout_sec: int = 6) -> Optional[Tuple[float, float]]:
        """Windows Konum Servisi üzerinden pencere açmadan (CREATE_NO_WINDOW) enlem/boylam alır."""
        if sys.platform != "win32":
            return None

        ps_script = (
            "Add-Type -AssemblyName System.Device; "
            "$watcher = New-Object System.Device.Location.GeoCoordinateWatcher; "
            "$watcher.Start(); "
            f"$limit = (Get-Date).AddSeconds({int(timeout_sec)}); "
            "while ($watcher.Status -ne 'Ready' -and $watcher.Permission -ne 'Denied' -and (Get-Date) -lt $limit) { "
            "Start-Sleep -Milliseconds 200 }; "
            "$loc = $watcher.Position.Location; "
            "$watcher.Stop(); "
            "if ($loc -and -not $loc.IsUnknown) { "
            "@{ lat = $loc.Latitude; lon = $loc.Longitude } | ConvertTo-Json -Compress }"
        )

        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
                capture_output=True,
                text=True,
                timeout=timeout_sec + 3,
                creationflags=creationflags,
            )
            output = (proc.stdout or "").strip()
            if output:
                data = json.loads(output)
                lat = float(data["lat"])
                lon = float(data["lon"])
                if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                    return lat, lon
        except Exception:
            pass
        return None

    def _reverse_geocode(self, lat: float, lon: float) -> Optional[Tuple[str, str]]:
        """Enlem/boylam bilgisini OpenStreetMap Nominatim ile Türkiye il/ilçesine çevirir."""
        try:
            url = (
                "https://nominatim.openstreetmap.org/reverse"
                f"?format=json&lat={lat:.6f}&lon={lon:.6f}&zoom=14&accept-language=tr"
            )
            raw = self._http_get_text(
                url,
                timeout=6,
                headers={"User-Agent": "JALE-Desktop-Assistant/8.9", "Accept": "application/json"},
            )
            data = json.loads(raw)
            addr = data.get("address") or {}
            city = addr.get("province") or addr.get("state") or addr.get("city")
            district = (
                addr.get("town")
                or addr.get("county")
                or addr.get("city_district")
                or addr.get("municipality")
                or addr.get("suburb")
                or city
            )
            if city:
                city_clean = re.sub(r"\s+İli$", "", str(city).strip(), flags=re.I)
                district_clean = re.sub(r"\s+İlçesi$", "", str(district or city_clean).strip(), flags=re.I)
                return city_clean, district_clean
        except Exception:
            pass
        return None

    def _detect_location_by_ip(self) -> Optional[Tuple[str, str]]:
        """Windows konum servisi kapalıysa IP üzerinden yedek il/ilçe tespiti yapar."""
        try:
            raw = self._http_get_text(
                "http://ip-api.com/json/?lang=tr&fields=status,regionName,city",
                timeout=5,
                headers={"Accept": "application/json"},
            )
            data = json.loads(raw)
            if data.get("status") == "success":
                city = str(data.get("regionName") or "").strip()
                district = str(data.get("city") or "").strip()
                if city:
                    return city, (district or city)
        except Exception:
            pass
        return None

    def detect_location(self) -> Tuple[str, str, str]:
        """Öncelik: 1) Windows GPS/Wi-Fi, 2) IP Konumu, 3) Varsayılan Konum."""
        coords = self._get_windows_coordinates()
        if coords:
            geo = self._reverse_geocode(coords[0], coords[1])
            if geo:
                return geo[0], geo[1], "Windows Konum"

        ip_loc = self._detect_location_by_ip()
        if ip_loc:
            return ip_loc[0], ip_loc[1], "IP Konumu"

        return self.fallback_city, self.fallback_district, "Varsayılan"

    def build_eczaneler_urls(self, city: str, district: str) -> List[str]:
        """https://www.eczaneler.gen.tr/ için öncelikli ilçe ve il URL listesini üretir."""
        city_slug = _url_slug(city)
        district_slug = _url_slug(district)
        urls: List[str] = []
        if city_slug and district_slug and district_slug != city_slug:
            urls.append(f"{self.source_base_url}/nobetci-{city_slug}-{district_slug}")
        if city_slug:
            urls.append(f"{self.source_base_url}/nobetci-{city_slug}")
        return urls

    def fetch_pharmacies(self, force_refresh: bool = False) -> dict:
        now = time.time()
        with self._lock:
            if not force_refresh and self._cache and (now - self._last_fetch) < self.cache_ttl_sec:
                return dict(self._cache)

        city, district, source = self.detect_location()
        urls = self.build_eczaneler_urls(city, district)

        pharmacies: List[dict] = []
        used_url = urls[0] if urls else f"{self.source_base_url}/"
        for url in urls:
            try:
                raw_html = self._http_get_text(url, timeout=max(self.http_timeout, 8))
                parsed = parse_eczaneler_gen_tr_html(raw_html, max_items=6)
                if parsed:
                    pharmacies = parsed
                    used_url = url
                    break
            except Exception:
                continue

        loc_label = f"{district} / {city}" if district and district.lower() != city.lower() else city
        result = {
            "ok": bool(pharmacies),
            "city": city,
            "district": district,
            "location_label": loc_label,
            "location_source": source,
            "source_site": "eczaneler.gen.tr",
            "source_url": used_url,
            "url": used_url,
            "updated_at": time.strftime("%H:%M"),
            "items": pharmacies,
            "error": None if pharmacies else "eczaneler.gen.tr üzerinden nöbetçi eczane verisi alınamadı.",
        }

        with self._lock:
            self._cache = result
            self._last_fetch = time.time()

        return dict(result)
