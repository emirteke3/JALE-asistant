"""v7.3 düzeltmeleri için regresyon testleri."""
import json
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from core import brain as brain_mod
from core import tools
from core.brain import JaleBrain
from ui.hud_server import HUDServer, HUDStateStore


def make_brain():
    with mock.patch.object(JaleBrain, "_detect_available_model", return_value="qwen3:4b"):
        return JaleBrain({"user_title": "Emir Bey"})


class SameOriginTests(unittest.TestCase):
    """WebView2/Chromium, HUD'un kendi sayfasından gelen POST isteklerine de Origin ekler."""

    def setUp(self):
        self.mic = []
        self.server = HUDServer(HUDStateStore(), {"hud": {"port": 0}}, lambda t: None,
                                lambda: self.mic.append(1))
        self.server.start()

    def tearDown(self):
        self.server.stop()

    def _post(self, origin):
        headers = {"Content-Type": "application/json"}
        if origin:
            headers["Origin"] = origin
        req = urllib.request.Request(self.server.url + "/api/action",
                                     data=json.dumps({"action": "toggle_mic"}).encode(),
                                     headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=3) as resp:
                return resp.status
        except urllib.error.HTTPError as err:
            return err.code

    def test_own_origin_is_accepted(self):
        self.assertEqual(self._post(self.server.url), 202)
        self.assertEqual(self._post(self.server.url.replace("127.0.0.1", "localhost")), 202)

    def test_other_port_is_still_rejected(self):
        self.assertEqual(self._post("http://127.0.0.1:1"), 403)
        self.assertEqual(self._post("https://evil.example"), 403)


class BrainBehaviourTests(unittest.TestCase):
    def test_expired_confirmation_does_not_swallow_new_command(self):
        b = make_brain()
        b.pending_action = "shutdown"
        b.pending_action_at = time.time() - 120
        with mock.patch.object(brain_mod, "windows_control", return_value="açıldı") as wc:
            reply = b.process("not defteri aç")
        wc.assert_called_once_with("open_app", "not defteri")
        self.assertIsNone(b.pending_action)
        self.assertIn("açıldı", reply)

    def test_long_sentence_ending_with_ac_goes_to_llm_not_app_launcher(self):
        b = make_brain()
        with mock.patch.object(brain_mod, "windows_control") as wc:
            routed = b._fast_route("hava çok sıcak olmuş bence sen yine de pencereyi aç")
        wc.assert_not_called()
        self.assertIsNone(routed)

    def test_path_with_spaces_still_opens(self):
        b = make_brain()
        with mock.patch.object(brain_mod, "windows_control", return_value="ok") as wc:
            b._fast_route(r"C:\Program Files\Foo Bar\app.exe aç")
        wc.assert_called_once_with("open_app", r"C:\Program Files\Foo Bar\app.exe")

    def test_constructor_does_not_block_when_ollama_is_down(self):
        started = time.perf_counter()
        JaleBrain({"ollama": {"base_url": "http://127.0.0.1:9"}})
        self.assertLess(time.perf_counter() - started, 3.0)


class DocumentTests(unittest.TestCase):
    def test_documents_never_overwrite_each_other(self):
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(tools, "get_desktop_docs_dir", return_value=Path(tmp)):
            first = tools.create_document("Rapor", "a", "txt")
            second = tools.create_document("Rapor", "b", "txt")
            self.assertNotEqual(first["path"], second["path"])
            self.assertEqual(Path(first["path"]).read_text(encoding="utf-8").splitlines()[0], "Rapor")
            self.assertTrue(Path(second["path"]).name.endswith("_2.txt"))

    def test_pdf_with_turkish_text_is_created_even_without_windows_fonts(self):
        try:
            import fpdf  # noqa: F401
        except ImportError:
            self.skipTest("fpdf2 kurulu değil")
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(tools, "get_desktop_docs_dir", return_value=Path(tmp)):
            result = tools.create_document("Çalışma Planı", "İğdır şehri güzeldir. ÇĞİÖŞÜ çğıöşü", "pdf")
            self.assertTrue(result["path"].endswith(".pdf"), result)
            self.assertGreater(Path(result["path"]).stat().st_size, 500)

    def test_long_titles_are_truncated(self):
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(tools, "get_desktop_docs_dir", return_value=Path(tmp)):
            result = tools.create_document("x" * 400, "içerik", "txt")
            self.assertLess(len(Path(result["path"]).name), 100)

    def test_user_folder_falls_back_to_home_off_windows(self):
        self.assertEqual(tools.user_folder("documents"), Path.home() / "Documents")


if __name__ == "__main__":
    unittest.main()
