"""JALE v8.0 Jarvis Python entegrasyon testleri."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.bekci import BekciAnalyzer
from core.brain import JaleBrain
from core.briefing import BriefingEngine
from core.live_radar import LiveRadar
from core.media_library import MediaLibraryManager
from core.meeting import MeetingManager
from core.news_center import NewsCenter
from ui.hud_server import HUDServer, HUDStateStore


class BekciTests(unittest.TestCase):
    def test_phishing_sms_gets_high_risk(self):
        with tempfile.TemporaryDirectory() as tmp:
            bekci = BekciAnalyzer(data_dir=tmp, user_title="Emir Bey")
            sms = "Kargonuz adres hatasi nedeniyle teslim edilemedi. Hemen tikla: http://ptt-kargo-destek.xyz/onay"
            rep = bekci.analyze_text(sms)
            self.assertTrue(rep["ok"])
            self.assertGreaterEqual(rep["puan"], 65)
            self.assertIn("YÜKSEK RİSK", rep["seviye"])
            self.assertEqual(len(bekci.get_history()), 1)

    def test_clean_url_gets_low_risk(self):
        with tempfile.TemporaryDirectory() as tmp:
            bekci = BekciAnalyzer(data_dir=tmp)
            rep = bekci.analyze_text("Resmi site: https://www.turkiye.gov.tr")
            self.assertEqual(rep["puan"], 0)
            self.assertEqual(rep["seviye"], "GÜVENLİ GÖRÜNÜYOR")


class BriefingAndNewsTests(unittest.TestCase):
    def test_briefing_uses_custom_opening(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {
                "user_title": "Emir Bey",
                "v8_modules": {
                    "city": "Balıkesir",
                    "briefing_opening": "Merhaba Emir Bey, nasıl yardımcı olabilirim",
                },
            }
            eng = BriefingEngine(config=cfg, data_dir=tmp)
            eng.add_agenda_item("Tarih dersi sınav hazırlığı", "10:00")
            with mock.patch.object(eng, "get_weather", return_value={
                "city": "Balıkesir", "temp": 18.0, "max": 21.0, "min": 11.0,
                "description": "Açık", "rain_prob": 10,
            }), mock.patch.object(eng, "get_markets", return_value={
                "source": "TCMB", "date": "07.12.2026",
                "items": [{"code": "USD", "name": "Dolar", "value": 34.50}],
            }), mock.patch.object(eng.news_center, "fetch_news", return_value=[
                {"kaynak": "TRT Haber", "baslik": "Örnek başlık", "ozet": "", "link": "", "tarih": ""}
            ]):
                res = eng.get_voice_briefing()
            self.assertTrue(res["sesli_metin"].startswith("Merhaba Emir Bey, nasıl yardımcı olabilirim."))
            self.assertIn("Balıkesir", res["sesli_metin"])
            self.assertIn("Tarih dersi sınav hazırlığı", res["sesli_metin"])

    def test_news_deduplication(self):
        nc = NewsCenter()
        fake = [
            {"kaynak": "TRT", "baslik": "İstanbulda yoğun kar yağışı bekleniyor", "ozet": "", "link": "", "tarih": ""},
            {"kaynak": "NTV", "baslik": "İstanbulda yoğun kar yağışı bekleniyor!", "ozet": "", "link": "", "tarih": ""},
            {"kaynak": "AA", "baslik": "Merkez Bankası faiz kararını açıkladı", "ozet": "", "link": "", "tarih": ""},
        ]
        with mock.patch.object(nc, "_fetch_rss", side_effect=[fake, [], []]):
            items = nc.fetch_news("gundem", limit=5, force=True)
        self.assertEqual(len(items), 2)


class MeetingAndLibraryTests(unittest.TestCase):
    def test_meeting_lifecycle_writes_markdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            mm = MeetingManager(user_title="Emir Bey")
            with mock.patch("core.meeting.get_desktop_docs_dir", return_value=Path(tmp)):
                mm.start_meeting("Zümre Toplantısı")
                mm.add_note("Sınav takvimi onaylandı ve karar alındı.")
                mm.add_note("Çalışma kağıtları yarın hazırlanacak.")
                res = mm.end_and_generate_minutes()
            self.assertTrue(res["ok"])
            self.assertTrue(Path(res["path"]).exists())
            content = Path(res["path"]).read_text(encoding="utf-8")
            self.assertIn("Zümre Toplantısı", content)
            self.assertIn("Sınav takvimi onaylandı", content)

    def test_library_add_and_recommend(self):
        with tempfile.TemporaryDirectory() as tmp:
            lib = MediaLibraryManager(data_dir=tmp, user_title="Emir Bey")
            add_res = lib.add_book("Beyaz Zambaklar Ülkesinde", author="Grigori Petrov", status="okundu")
            self.assertTrue(add_res["ok"])
            lst = lib.list_books()
            self.assertEqual(lst["count"], 1)
            rec = lib.recommend_books(topic="tarih")
            self.assertTrue(rec["ok"])
            self.assertTrue(all(b["baslik"] != "Beyaz Zambaklar Ülkesinde" for b in rec["recommendations"]))


class LiveRadarAndBrainTests(unittest.TestCase):
    def test_live_radar_fallback_when_offline(self):
        radar = LiveRadar(timeout=1, user_title="Emir Bey")
        with mock.patch("urllib.request.urlopen", side_effect=OSError("no net")):
            res = radar.get_voice_summary(focus="deprem")
        self.assertTrue(res["ok"])
        self.assertEqual(res["layers"]["deprem_tr"]["durum"], "yok")

    def test_brain_routes_v8_commands_without_llm(self):
        cfg = {
            "user_title": "Emir Bey",
            "v8_modules": {"briefing_opening": "Merhaba Emir Bey, nasıl yardımcı olabilirim"},
        }
        with mock.patch.object(JaleBrain, "_warm_up", return_value=None):
            brain = JaleBrain(cfg)
        rep = brain.process("Bekçi analiz et http://ptt-kargo.xyz/giris")
        self.assertIn("Bekçi analizi tamamlandı", rep)
        self.assertIn("Risk puanı", rep)


class HUDv8ApiTests(unittest.TestCase):
    def test_v8_bekci_endpoint(self):
        import urllib.request

        store = HUDStateStore()
        srv = HUDServer(
            store,
            {"hud": {"host": "127.0.0.1", "port": 0}},
            lambda t: None,
            lambda: None,
            lambda: None,
        )
        srv.start()
        try:
            body = json.dumps({"text": "http://edevlet-iade.xyz/giris"}).encode("utf-8")
            req = urllib.request.Request(
                srv.url + "/api/v8/bekci",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                data = json.loads(resp.read())
            self.assertTrue(data["ok"])
            self.assertGreaterEqual(data["puan"], 65)
        finally:
            srv.stop()


if __name__ == "__main__":
    unittest.main()
