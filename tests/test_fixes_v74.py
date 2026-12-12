"""v7.4 düzeltmeleri için regresyon testleri."""
import json
import unittest
from unittest import mock

from core import desktop_manager, tools
from ui.hud_server import HUDServer, HUDStateStore


class TurkishCaseMatchingTests(unittest.TestCase):
    def test_tr_lower_handles_dotted_and_dotless_i(self):
        self.assertEqual(desktop_manager.tr_lower("İNDİRİLENLER"), "indirilenler")
        self.assertEqual(desktop_manager.tr_lower("IŞIK"), "ışık")

    def test_open_folder_resolves_capital_dotted_i_on_windows(self):
        fake_dir = tools.Path("/fake/Downloads")
        with mock.patch.object(tools.os, "name", "nt"), \
             mock.patch.object(tools, "user_folder", return_value=fake_dir) as uf, \
             mock.patch.object(tools, "desktop_open_path", return_value={"ok": True, "message": "Açıldı"}) as dop:
            msg = tools.windows_control("open_folder", "İndirilenler")
        uf.assert_called_once_with("downloads")
        dop.assert_called_once_with("/fake/Downloads")
        self.assertEqual(msg, "Açıldı")


class WebSearchCleanupTests(unittest.TestCase):
    def test_wikipedia_fallback_unescapes_html_entities_and_tags(self):
        fake_payload = json.dumps({
            "query": {
                "search": [{
                    "title": "Ankara",
                    "snippet": "<span class=\"searchmatch\">Ankara</span> &amp; &quot;Başkent&quot; <b>Türkiye</b>"
                }]
            }
        }).encode("utf-8")

        class FakeResp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return fake_payload

        with mock.patch.object(tools, "check_internet", return_value=True), \
             mock.patch.dict(tools.sys.modules, {"ddgs": None, "duckduckgo_search": None}), \
             mock.patch.object(tools.urllib.request, "urlopen", return_value=FakeResp()):
            res = tools.web_search("Ankara")
        self.assertTrue(res["online"])
        self.assertEqual(res["results"][0]["body"], 'Ankara & "Başkent" Türkiye')


class MainAppSafetyTests(unittest.TestCase):
    def test_on_wake_respects_auto_show_false_and_resumes_mic_after_speak_error(self):
        import jale_main
        app = object.__new__(jale_main.JaleApplication)
        app.config = {"hud": {"auto_show_on_wake": False}, "wake_reply": "Efendim?"}
        app.user_title = "Emir Bey"
        app.store = HUDStateStore()
        app.store.mic_muted = False
        app.voice_in = mock.MagicMock()
        app.voice_out = mock.MagicMock()
        app.voice_out.speak.side_effect = RuntimeError("ses hatası")
        app.show_hud = mock.MagicMock()

        with self.assertRaises(RuntimeError):
            app._on_wake("")
        app.show_hud.assert_not_called()
        app.voice_in.pause.assert_called_once()
        app.voice_in.resume.assert_called_once()

    def test_show_hud_falls_back_to_browser_when_webview_missing(self):
        import jale_main
        app = object.__new__(jale_main.JaleApplication)
        app._webview_window = None
        app.hud_server = mock.MagicMock()
        app.show_hud()
        app.hud_server.open_browser_app_window.assert_called_once()


if __name__ == "__main__":
    unittest.main()
