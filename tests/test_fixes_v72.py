"""v7.2 düzeltmeleri için regresyon testleri."""
import unittest
import urllib.error
import urllib.request
from unittest import mock

from core import brain as brain_mod
from core import tools
from core.brain import JaleBrain, tr_lower
from core.voice_in import BackgroundVoiceListener
from ui.hud_server import HUDServer, HUDStateStore


def make_brain():
    with mock.patch.object(JaleBrain, "_detect_available_model", return_value="qwen3:4b"):
        return JaleBrain({"user_title": "Emir Bey"})


class RoutingTests(unittest.TestCase):
    def test_volume_commands_not_treated_as_apps(self):
        b = make_brain()
        with mock.patch.object(brain_mod, "windows_control", return_value="ok") as wc:
            for phrase, action in [("sesi kapat", "volume_mute"), ("sesi aç", "volume_up"),
                                   ("Sesi kıs", "volume_down")]:
                wc.reset_mock()
                _, reply = b._fast_route(phrase)
                wc.assert_called_once_with(action)
                self.assertTrue(reply.startswith("Emir Bey,"))

    def test_app_open_still_works(self):
        b = make_brain()
        with mock.patch.object(brain_mod, "windows_control", return_value="açıldı") as wc:
            b._fast_route("not defteri aç")
            wc.assert_called_once_with("open_app", "not defteri")

    def test_turkish_lower(self):
        self.assertEqual(tr_lower("SESİ KAPAT"), "sesi kapat")
        self.assertEqual(tr_lower("IŞIK"), "ışık")

    def test_cancel_pending_with_sentence(self):
        b = make_brain()
        b._fast_route("bilgisayarı kapat")
        self.assertEqual(b.pending_action, "shutdown")
        b._fast_route("kapatmayı iptal et")
        self.assertIsNone(b.pending_action)

    def test_confirmation_with_punctuation(self):
        b = make_brain()
        b._fast_route("bilgisayarı kapat")
        with mock.patch.object(brain_mod, "windows_control", return_value="tamam") as wc:
            b._fast_route("Evet.")
            wc.assert_called_once_with("shutdown")


class ToolsTests(unittest.TestCase):
    def test_analyze_pc_without_gpu_does_not_crash(self):
        no_gpu = {"available": False, "name": "Algılanamadı", "load": None, "temp": None,
                  "mem_used": None, "mem_total": None, "sensor": None}
        with mock.patch.object(tools, "get_gpu_info", return_value=no_gpu), \
             mock.patch.object(tools, "check_internet", return_value=False):
            report = tools.analyze_pc(detailed=False)
        self.assertIn("İnternet Bağlantısı", report)


class WakeWordTests(unittest.TestCase):
    def setUp(self):
        self.listener = BackgroundVoiceListener(
            {"voice_in": {}}, lambda c: None, lambda c: None, lambda l: None,
            lambda s: None, lambda t: None)

    def test_wake_detected(self):
        self.assertEqual(self.listener._match_wake("Jale saat kaç"), "saat kaç")
        self.assertEqual(self.listener._match_wake("hey jale"), "")

    def test_common_words_do_not_wake(self):
        for text in ("kale çok eski", "dale bak", "bugün hava güzel"):
            self.assertIsNone(self.listener._match_wake(text), text)


class HostHeaderTests(unittest.TestCase):
    def setUp(self):
        self.server = HUDServer(HUDStateStore(), {"hud": {"port": 0}}, lambda t: None, lambda: None)
        self.server.start()

    def tearDown(self):
        self.server.stop()

    def test_rebinding_host_rejected(self):
        req = urllib.request.Request(self.server.url + "/api/state", headers={"Host": "evil.example.com"})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=3)
        self.assertEqual(ctx.exception.code, 403)

    def test_loopback_host_ok(self):
        with urllib.request.urlopen(self.server.url + "/api/state", timeout=3) as resp:
            self.assertEqual(resp.status, 200)


if __name__ == "__main__":
    unittest.main()
