import json
import threading
import unittest
import urllib.error
import urllib.request

from ui.hud_server import HUDServer, HUDStateStore


class HUDServerTests(unittest.TestCase):
    def setUp(self):
        self.commands = []
        self.command_event = threading.Event()
        self.mic_toggles = []
        self.listen_calls = []
        self.store = HUDStateStore()
        self.server = HUDServer(
            self.store,
            {"hud": {"host": "127.0.0.1", "port": 0, "trusted_origins": ["https://panel.example.test"]}},
            lambda text: (self.commands.append(text), self.command_event.set()),
            lambda: self.mic_toggles.append(True),
            lambda: self.listen_calls.append(True),
        )
        self.server.start()

    def tearDown(self):
        self.server.stop()

    def request(self, path, method="GET", payload=None, origin=None, headers=None):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request_headers = dict(headers or {})
        if origin:
            request_headers["Origin"] = origin
        if data is not None:
            request_headers.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(self.server.url + path, data=data, headers=request_headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=3) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.headers, error.read()

    def test_health_endpoint_returns_snapshot(self):
        status, headers, body = self.request("/api/health")
        payload = json.loads(body)
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["state"], "IDLE")
        self.assertEqual(headers.get("Cache-Control"), "no-store")

    def test_trusted_origin_gets_explicit_cors(self):
        status, headers, _ = self.request("/api/state", origin="https://panel.example.test")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), "https://panel.example.test")

    def test_untrusted_origin_is_rejected(self):
        status, _, _ = self.request("/api/state", origin="https://attacker.example")
        self.assertEqual(status, 403)

    def test_localhost_origin_must_also_be_explicitly_trusted(self):
        status, _, _ = self.request("/api/state", origin="http://localhost:9999")
        self.assertEqual(status, 403)

    def test_command_endpoint_validates_and_dispatches_text(self):
        status, _, body = self.request("/api/command", "POST", {"text": "bilgisayarı analiz et"})
        self.assertEqual(status, 202)
        self.assertTrue(json.loads(body)["accepted"])
        self.assertTrue(self.command_event.wait(1))
        self.assertEqual(self.commands, ["bilgisayarı analiz et"])

    def test_command_endpoint_rejects_empty_text(self):
        status, _, _ = self.request("/api/command", "POST", {"text": "  "})
        self.assertEqual(status, 400)

    def test_action_endpoint_rejects_unknown_actions(self):
        status, _, _ = self.request("/api/action", "POST", {"action": "shutdown"})
        self.assertEqual(status, 400)
        self.assertEqual(self.mic_toggles, [])

    def test_payload_limit_is_enforced(self):
        status, _, _ = self.request(
            "/api/command", "POST", {"text": "x"}, headers={"Content-Length": "20000"}
        )
        self.assertEqual(status, 413)

    def test_configured_public_bind_is_forced_to_loopback(self):
        server = HUDServer(self.store, {"hud": {"host": "0.0.0.0", "port": 0}}, lambda _x: None, lambda: None)
        self.assertEqual(server.host, "127.0.0.1")

    def test_files_api_lists_requested_directory(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "JALE.txt").write_text("ok", encoding="utf-8")
            status, _, body = self.request("/api/files?path=" + __import__("urllib.parse").parse.quote(tmp))
        payload = json.loads(body)
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["items"][0]["name"], "JALE.txt")

    def test_apps_api_returns_structured_result(self):
        status, _, body = self.request("/api/apps")
        payload = json.loads(body)
        self.assertIn(status, (200, 503))
        self.assertIn("ok", payload)
        self.assertIn("items", payload)

    def test_destructive_desktop_action_requires_confirmation(self):
        from unittest.mock import patch
        with patch("ui.hud_server.desktop_action") as action:
            status, _, body = self.request("/api/desktop", "POST", {"action": "recycle_path", "path": "C:/demo.txt"})
        self.assertEqual(status, 409)
        self.assertFalse(json.loads(body)["ok"])
        action.assert_not_called()

    def test_close_file_action_is_forwarded_to_desktop_manager(self):
        from unittest.mock import patch
        with patch("ui.hud_server.desktop_action", return_value={"ok": True, "message": "Dosya penceresi kapatıldı."}) as action:
            status, _, body = self.request("/api/desktop", "POST", {"action": "close_file", "path": "C:/demo.pdf"})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])
        action.assert_called_once()

    def test_desktop_action_allow_list(self):
        status, _, body = self.request("/api/desktop", "POST", {"action": "shell", "command": "whoami"})
        self.assertEqual(status, 400)
        self.assertFalse(json.loads(body)["ok"])


if __name__ == "__main__":
    unittest.main()
