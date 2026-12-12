"""JALE v8.1 Dinleme/Analiz Durdur-Devam ve Mark II HUD testleri."""
import json
import unittest
import urllib.request
from pathlib import Path

from ui.hud_server import HUDServer, HUDStateStore

ROOT = Path(__file__).resolve().parents[1]


class V81PauseResumeTests(unittest.TestCase):
    def setUp(self):
        self.store = HUDStateStore()
        self.mic_calls = 0
        self.analysis_calls = 0

        def toggle_mic():
            self.mic_calls += 1
            self.store.mic_muted = not self.store.mic_muted

        def toggle_analysis():
            self.analysis_calls += 1
            self.store.analysis_paused = not self.store.analysis_paused

        self.server = HUDServer(
            self.store,
            {"hud": {"host": "127.0.0.1", "port": 0}},
            lambda t: None,
            toggle_mic,
            lambda: None,
            on_toggle_analysis=toggle_analysis,
        )
        self.server.start()

    def tearDown(self):
        self.server.stop()

    def _post_action(self, action: str):
        body = json.dumps({"action": action}).encode("utf-8")
        req = urllib.request.Request(
            self.server.url + "/api/action",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            return resp.status, json.loads(resp.read())

    def test_toggle_listening_pauses_and_resumes(self):
        st1, p1 = self._post_action("toggle_listening")
        self.assertEqual(st1, 202)
        self.assertTrue(p1["mic_muted"])
        self.assertTrue(self.store.snapshot()["mic_muted"])

        st2, p2 = self._post_action("toggle_listening")
        self.assertEqual(st2, 202)
        self.assertFalse(p2["mic_muted"])
        self.assertEqual(self.mic_calls, 2)

    def test_toggle_analysis_pauses_and_resumes(self):
        st1, p1 = self._post_action("toggle_analysis")
        self.assertEqual(st1, 202)
        self.assertTrue(p1["analysis_paused"])
        self.assertTrue(self.store.snapshot()["analysis_paused"])

        st2, p2 = self._post_action("toggle_analysis")
        self.assertEqual(st2, 202)
        self.assertFalse(p2["analysis_paused"])
        self.assertEqual(self.analysis_calls, 2)

    def test_hud_html_has_mark2_design_and_pause_buttons(self):
        html = (ROOT / "ui" / "hud.html").read_text(encoding="utf-8")
        self.assertIn("JALE // MARK II", html)
        self.assertIn("btn-listen-toggle", html)
        self.assertIn("btn-analysis-toggle", html)
        self.assertIn("Dinlemeyi Durdur", html)
        self.assertIn("Analizi Durdur", html)
        self.assertIn("hud-core-canvas", html)
        self.assertIn("trBeacon", html)
        self.assertIn("project3D", html)


if __name__ == "__main__":
    unittest.main()
