import json
import unittest
from unittest.mock import patch

from core.tools import _extract_pharmacy_location, _parse_eczaneler_html
from core.brain import JaleBrain


class TestV88AutoWebSearch(unittest.TestCase):
    def test_extract_pharmacy_location_bigadic(self):
        city, district = _extract_pharmacy_location("bugün bigadiçte nöbetçi eczane hangisi")
        self.assertEqual(city, "balikesir")
        self.assertEqual(district, "bigadic")

    def test_extract_pharmacy_location_default_city(self):
        city, district = _extract_pharmacy_location("nöbetçi eczane hangisi", default_city="Balıkesir")
        self.assertEqual(city, "balikesir")
        self.assertEqual(district, "")

    def test_parse_eczaneler_html(self):
        sample_html = """
        <div id="nav-bugun">
            <div class="card">
                <span class="isim">Bigadiç Eczanesi</span>
                <div class="col-lg-6">Camii Mahallesi Belediye Caddesi No:38 Bigadiç / Balıkesir</div>
                <a href="tel:02666141059">0 (266) 614-10-59</a>
            </div>
        </div>
        """
        res = _parse_eczaneler_html(sample_html)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["name"], "Bigadiç Eczanesi")
        self.assertIn("Belediye Caddesi", res[0]["address"])
        self.assertIn("266", res[0]["phone"])

    def test_should_auto_web_search(self):
        with open("config.json", "r", encoding="utf-8") as f:
            cfg = json.load(f)
        self.assertTrue(cfg["ai_hub"]["auto_web_search"])
        brain = JaleBrain.__new__(JaleBrain)
        brain.auto_web_search = True
        self.assertTrue(brain._should_auto_web_search("bugün bigadiçte nöbetçi eczane hangisi"))
        self.assertTrue(brain._should_auto_web_search("dolar kaç tl?"))
        self.assertTrue(brain._should_auto_web_search("Mustafa Kemal Atatürk kimdir"))
        self.assertFalse(brain._should_auto_web_search("merhaba"))
        self.assertFalse(brain._should_auto_web_search("nasılsın"))
        self.assertFalse(brain._should_auto_web_search("teşekkür ederim"))

    def test_process_routes_pharmacy_to_web_search(self):
        with open("config.json", "r", encoding="utf-8") as f:
            cfg = json.load(f)
        with patch.object(JaleBrain, "_warm_up", return_value=None), \
             patch.object(JaleBrain, "_ollama_alive", return_value=False), \
             patch("core.brain.web_search", return_value={
                 "online": True,
                 "source": "nobetci_eczane",
                 "location": "Bigadic / Balikesir",
                 "results": [{"title": "Bigadiç Eczanesi", "body": "Belediye Cd. No:38 | Tel: 0266 614 10 59"}],
                 "summary_text": "1. Bigadiç Eczanesi — Belediye Cd. No:38 | Tel: 0266 614 10 59",
             }) as mock_ws:
            brain = JaleBrain(cfg)
            reply = brain.process("bugün bigadiçte nöbetçi eczane hangisi")
            mock_ws.assert_called_once()
            self.assertIn("Bigadiç Eczanesi", reply)
            self.assertIn("0266 614 10 59", reply)


if __name__ == "__main__":
    unittest.main()
