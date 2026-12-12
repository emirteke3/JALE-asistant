import gzip
import json
import re
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

from core.pharmacy_radar import PharmacyRadar, _url_slug, parse_eczaneler_gen_tr_html
from ui.hud_server import HUDServer, HUDStateStore

ROOT = Path(__file__).resolve().parents[1]

SAMPLE_ECZANELER_GEN_TR_HTML = """
<div class="tab-content">
  <div class="tab-pane fade" id="nav-dun">
    <span class="isim">Dünkü Eczanesi</span>
    <div class="col-lg-6">Eski Mahalle No:1 Bigadiç / Balıkesir</div>
    <div class="col-lg-3 py-lg-2"><a href="tel:02666140000">0 (266) 614-00-00</a></div>
  </div>
  <div class="tab-pane fade show active" id="nav-bugun">
    <a href="/eczane/balikesir-bigadic-can-eczanesi"><span class="isim">Can Eczanesi</span></a>
    <div class="col-lg-6">Cami Mahallesi, Atatürk Caddesi, No:30 Bigadiç / Balıkesir</div>
    <div class="col-lg-3 py-lg-2">0 (266) 614-32-10</div>
    <span class="isim">Merkez Eczanesi</span>
    <div class="col-lg-6">Fethibey Mahallesi, 1 Temmuz Caddesi No:1<br>» Belediye yanı Bigadiç / Balıkesir</div>
    <div class="col-lg-3 py-lg-2">0 (266) 614-50-20</div>
  </div>
</div>
"""

SAMPLE_NIGHT_ACTIVE_HTML = """
<div class="tab-content">
  <div class="tab-pane fade show active" id="nav-dun">
    <span class="isim">Gece Nöbetçi Eczanesi</span>
    <div class="col-lg-6">Abacı Mahallesi, Atatürk Caddesi No:160/A Bigadiç / Balıkesir</div>
    <div class="col-lg-3 py-lg-2">0 (266) 614-62-00</div>
  </div>
  <div class="tab-pane fade" id="nav-bugun">
    <span class="isim">Gündüz Sonraki Eczane</span>
    <div class="col-lg-6">Çavuş Mahallesi No:20 Bigadiç / Balıkesir</div>
    <div class="col-lg-3 py-lg-2">0 (266) 614-49-44</div>
  </div>
</div>
"""


class TestV89PharmacyPanel(unittest.TestCase):
    def test_url_slug_turkish(self):
        self.assertEqual(_url_slug("Balıkesir"), "balikesir")
        self.assertEqual(_url_slug("Bigadiç İlçesi"), "bigadic")
        self.assertEqual(_url_slug("Şişli"), "sisli")

    def test_build_eczaneler_gen_tr_urls(self):
        radar = PharmacyRadar(config={"v8_modules": {"city": "Balıkesir", "district": "Bigadiç"}})
        urls = radar.build_eczaneler_urls("Balıkesir", "Bigadiç")
        self.assertEqual(
            urls,
            [
                "https://www.eczaneler.gen.tr/nobetci-balikesir-bigadic",
                "https://www.eczaneler.gen.tr/nobetci-balikesir",
            ],
        )

    def test_parse_active_tab_day_and_night(self):
        day_items = parse_eczaneler_gen_tr_html(SAMPLE_ECZANELER_GEN_TR_HTML)
        self.assertEqual(len(day_items), 2)
        self.assertEqual(day_items[0]["name"], "Can Eczanesi")
        self.assertIn("Atatürk Caddesi", day_items[0]["address"])
        self.assertEqual(day_items[0]["phone"], "0 (266) 614-32-10")

        night_items = parse_eczaneler_gen_tr_html(SAMPLE_NIGHT_ACTIVE_HTML)
        self.assertEqual(len(night_items), 1)
        self.assertEqual(night_items[0]["name"], "Gece Nöbetçi Eczanesi")
        self.assertEqual(night_items[0]["phone"], "0 (266) 614-62-00")

    def test_windows_location_priority_and_cache(self):
        radar = PharmacyRadar(config={"v8_modules": {"city": "Balıkesir", "district": "Bigadiç"}})
        with patch.object(radar, "_get_windows_coordinates", return_value=(39.3917, 28.1317)),              patch.object(radar, "_reverse_geocode", return_value=("Balıkesir", "Bigadiç")),              patch.object(radar, "_http_get_text", return_value=SAMPLE_ECZANELER_GEN_TR_HTML) as mock_get:
            res1 = radar.fetch_pharmacies(force_refresh=False)
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["location_source"], "Windows Konum")
            self.assertEqual(res1["source_site"], "eczaneler.gen.tr")
            self.assertEqual(res1["source_url"], "https://www.eczaneler.gen.tr/nobetci-balikesir-bigadic")
            self.assertEqual(len(res1["items"]), 2)
            self.assertEqual(res1["items"][0]["name"], "Can Eczanesi")

            # Cache hit -> _http_get_text should not be called again
            res2 = radar.fetch_pharmacies(force_refresh=False)
            self.assertEqual(mock_get.call_count, 1)
            self.assertEqual(res2["items"][0]["name"], "Can Eczanesi")

            # Force refresh -> _http_get_text called again
            radar.fetch_pharmacies(force_refresh=True)
            self.assertEqual(mock_get.call_count, 2)

    def test_ip_fallback_when_windows_unavailable(self):
        radar = PharmacyRadar(config={"v8_modules": {"city": "Balıkesir", "district": "Bigadiç"}})
        with patch.object(radar, "_get_windows_coordinates", return_value=None),              patch.object(radar, "_detect_location_by_ip", return_value=("İzmir", "Bornova")):
            city, district, src = radar.detect_location()
            self.assertEqual((city, district, src), ("İzmir", "Bornova", "IP Konumu"))

    def test_config_fallback_when_all_location_fail(self):
        radar = PharmacyRadar(config={"v8_modules": {"city": "Balıkesir", "district": "Bigadiç"}})
        with patch.object(radar, "_get_windows_coordinates", return_value=None),              patch.object(radar, "_detect_location_by_ip", return_value=None):
            city, district, src = radar.detect_location()
            self.assertEqual((city, district, src), ("Balıkesir", "Bigadiç", "Varsayılan"))

    def test_hud_server_pharmacy_endpoints(self):
        store = HUDStateStore()
        cfg = {"hud": {"host": "127.0.0.1", "port": 0}, "v8_modules": {"city": "Balıkesir", "district": "Bigadiç"}}
        srv = HUDServer(store, cfg, on_text_command=lambda _: None, on_toggle_mic=lambda: None)
        fake_payload = {
            "ok": True,
            "city": "Balıkesir",
            "district": "Bigadiç",
            "location_label": "Bigadiç / Balıkesir",
            "location_source": "Windows Konum",
            "source_site": "eczaneler.gen.tr",
            "source_url": "https://www.eczaneler.gen.tr/nobetci-balikesir-bigadic",
            "url": "https://www.eczaneler.gen.tr/nobetci-balikesir-bigadic",
            "updated_at": "03:40",
            "items": [{"name": "Can Eczanesi", "address": "Atatürk Cad.", "phone": "0 (266) 614-32-10"}],
            "error": None,
        }
        try:
            srv.start()
            with patch.object(srv.pharmacy_radar, "fetch_pharmacies", return_value=fake_payload) as mock_fetch:
                for ep in ("/api/v8/pharmacy", "/api/nobetci-eczane?refresh=1"):
                    with urllib.request.urlopen(f"{srv.url}{ep}", timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        body = json.loads(resp.read().decode("utf-8"))
                        self.assertTrue(body["ok"])
                        self.assertEqual(body["source_site"], "eczaneler.gen.tr")
                        self.assertEqual(body["items"][0]["name"], "Can Eczanesi")
                mock_fetch.assert_any_call(force_refresh=False)
                mock_fetch.assert_any_call(force_refresh=True)
        finally:
            srv.stop()

    def test_hud_html_places_pharmacy_at_bottom_of_left_column(self):
        html_text = (ROOT / "ui" / "hud.html").read_text(encoding="utf-8")
        m = re.search(r'<aside class="col-left">(.*?)</aside>', html_text, flags=re.S)
        self.assertIsNotNone(m)
        col_left = m.group(1)
        sections = re.findall(r'<section[^>]*>', col_left)
        self.assertGreaterEqual(len(sections), 4)
        self.assertIn('id="jale-pharmacy-panel"', sections[-1])
        self.assertIn("/api/v8/pharmacy", html_text)
        self.assertIn("eczaneler.gen.tr", html_text)

    def test_spec_includes_pharmacy_radar(self):
        spec_text = (ROOT / "JALE.spec").read_text(encoding="utf-8")
        self.assertIn('"core.pharmacy_radar"', spec_text)


if __name__ == "__main__":
    unittest.main()
