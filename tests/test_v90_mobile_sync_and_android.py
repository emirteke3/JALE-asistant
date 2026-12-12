import json
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from core.mobile_sync import MobileSyncServer
from core.pharmacy_radar import PharmacyRadar
from ui.hud_server import HUDServer, HUDStateStore

ROOT = Path(__file__).resolve().parents[1]


class TestV90MobileSyncAndAndroid(unittest.TestCase):
    def setUp(self):
        self.commands = []
        self.cmd_evt = threading.Event()
        self.actions = []
        self.store = HUDStateStore()
        self.store.set_state("IDLE")
        self.store.add_log("JALE", "Sistemler hazır.")
        self.pharmacy = PharmacyRadar(config={"v8_modules": {"city": "Balıkesir", "district": "Bigadiç"}})
        self.sync = MobileSyncServer(
            store=self.store,
            config={
                "assistant_name": "JALE",
                "user_title": "Emir Bey",
                "mobile_sync": {
                    "enabled": True,
                    "bind_host": "127.0.0.1",
                    "port": 0,
                    "pair_code": "JALE-4242",
                    "allow_clipboard_sync": False,
                },
            },
            on_text_command=lambda t: (self.commands.append(t), self.cmd_evt.set()),
            on_toggle_mic=lambda: self.actions.append("toggle"),
            on_listen_now=lambda: self.actions.append("listen"),
            on_cancel=lambda: self.actions.append("cancel"),
            pharmacy_radar=self.pharmacy,
        )
        self.sync.start()
        self.base_url = f"http://127.0.0.1:{self.sync.bound_port}"

    def tearDown(self):
        self.sync.stop()

    def _req(self, path, method="GET", payload=None, token=None):
        headers = {}
        if token is not None:
            headers["X-JALE-Token"] = token
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=3) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_ping_is_public(self):
        status, body = self._req("/api/mobile/ping")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["version"], "9.0")

    def test_unauthorized_request_rejected(self):
        status, body = self._req("/api/mobile/state")
        self.assertEqual(status, 401)
        self.assertFalse(body["ok"])

        status2, _ = self._req("/api/mobile/state", token="WRONG-0000")
        self.assertEqual(status2, 401)

    def test_authorized_state_and_command(self):
        status, body = self._req("/api/mobile/state", token="JALE-4242")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["state"], "IDLE")

        st_cmd, body_cmd = self._req("/api/mobile/command", "POST", {"text": "Aydınlat beni"}, token="JALE-4242")
        self.assertEqual(st_cmd, 202)
        self.assertTrue(body_cmd["accepted"])
        self.assertTrue(self.cmd_evt.wait(1))
        self.assertEqual(self.commands, ["Aydınlat beni"])

    def test_mobile_pharmacy_endpoint(self):
        fake = {"ok": True, "source_site": "eczaneler.gen.tr", "items": [{"name": "Can Eczanesi"}]}
        with patch.object(self.pharmacy, "fetch_pharmacies", return_value=fake):
            status, body = self._req("/api/mobile/pharmacy", token="JALE-4242")
        self.assertEqual(status, 200)
        self.assertEqual(body["items"][0]["name"], "Can Eczanesi")

    def test_clipboard_sync_roundtrip(self):
        st1, b1 = self._req("/api/mobile/clipboard", "POST", {"text": "https://eczaneler.gen.tr"}, token="JALE-4242")
        self.assertEqual(st1, 200)
        self.assertTrue(b1["ok"])

        st2, b2 = self._req("/api/mobile/clipboard", token="JALE-4242")
        self.assertEqual(st2, 200)
        self.assertEqual(b2["items"][0]["text"], "https://eczaneler.gen.tr")

    def test_hud_server_exposes_mobile_sync_info_and_regenerates_code(self):
        store = HUDStateStore()
        srv = HUDServer(
            store,
            {"hud": {"host": "127.0.0.1", "port": 0}, "mobile_sync": {"enabled": False, "pair_code": "JALE-1111"}},
            lambda _: None,
            lambda: None,
        )
        try:
            srv.start()
            with urllib.request.urlopen(f"{srv.url}/api/v9/mobile-sync", timeout=3) as resp:
                info = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(info["pair_code"], "JALE-1111")

            req = urllib.request.Request(
                f"{srv.url}/api/v9/mobile-sync/regenerate",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                regen = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(regen["ok"])
            self.assertTrue(regen["pair_code"].startswith("JALE-"))
        finally:
            srv.stop()

    def test_android_project_and_workflow_exist(self):
        self.assertTrue((ROOT / "android_app" / "pubspec.yaml").exists())
        self.assertTrue((ROOT / "android_app" / "lib" / "main.dart").exists())
        self.assertTrue((ROOT / "android_app" / "test" / "widget_test.dart").exists())
        wf = (ROOT / ".github" / "workflows" / "build-apk.yml").read_text(encoding="utf-8")
        self.assertIn("flutter build apk", wf)
        self.assertIn("usesCleartextTraffic", wf)
        spec = (ROOT / "JALE.spec").read_text(encoding="utf-8")
        self.assertIn('"core.mobile_sync"', spec)


if __name__ == "__main__":
    unittest.main()
