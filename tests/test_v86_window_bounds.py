"""v8.6 pencere boyutu, X/Y konum sabitleme ve komut sonrası küçülmeme testleri."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


class WindowBoundsV86Tests(unittest.TestCase):
    def test_config_json_has_window_position_and_bounds_settings(self):
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        hud = cfg["hud"]
        self.assertIn("window_width", hud)
        self.assertIn("window_height", hud)
        self.assertIn("window_x", hud)
        self.assertIn("window_y", hud)
        self.assertIn("maximized", hud)
        self.assertIn("fullscreen", hud)
        self.assertIn("resizable", hud)
        self.assertIn("remember_window_bounds", hud)
        self.assertEqual(hud["window_x"], 100)
        self.assertEqual(hud["window_y"], 80)

    def test_show_hud_does_not_call_restore_when_already_visible_or_maximized(self):
        import jale_main
        app = object.__new__(jale_main.JaleApplication)
        app._webview_window = mock.MagicMock()
        app._window_minimized = False
        app._window_maximized = True
        app._window_hidden = False

        app.show_hud()

        app._webview_window.show.assert_called_once()
        app._webview_window.restore.assert_not_called()

    def test_show_hud_restores_and_remaximizes_only_when_minimized(self):
        import jale_main
        app = object.__new__(jale_main.JaleApplication)
        app._webview_window = mock.MagicMock()
        app._window_minimized = True
        app._window_maximized = True
        app._window_hidden = False

        app.show_hud()

        app._webview_window.show.assert_called_once()
        app._webview_window.restore.assert_called_once()
        app._webview_window.maximize.assert_called_once()
        self.assertFalse(app._window_minimized)

    def test_resize_and_move_persist_bounds_and_ignore_minimized_sentinel(self):
        import jale_main
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_file = os.path.join(tmpdir, "config.json")
            initial = {
                "hud": {
                    "window_width": 1280,
                    "window_height": 760,
                    "window_x": 100,
                    "window_y": 80,
                    "maximized": False,
                    "fullscreen": False,
                    "remember_window_bounds": True,
                }
            }
            with open(cfg_file, "w", encoding="utf-8") as fh:
                json.dump(initial, fh)

            app = object.__new__(jale_main.JaleApplication)
            app.config = initial
            app._window_maximized = False
            app._window_minimized = False

            with mock.patch.object(jale_main, "_config_path", return_value=cfg_file):
                app._on_window_resized(1100, 720)
                app._on_window_moved(240, 140)
                # Windows simge durumu koordinatı yoksayılmalı
                app._on_window_moved(-32000, -32000)
                # Çok küçük geçersiz boyut yoksayılmalı
                app._on_window_resized(120, 80)

            saved = json.loads(Path(cfg_file).read_text(encoding="utf-8"))
            self.assertEqual(saved["hud"]["window_width"], 1100)
            self.assertEqual(saved["hud"]["window_height"], 720)
            self.assertEqual(saved["hud"]["window_x"], 240)
            self.assertEqual(saved["hud"]["window_y"], 140)

    def test_fixed_bounds_mode_does_not_overwrite_config(self):
        import jale_main
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_file = os.path.join(tmpdir, "config.json")
            initial = {
                "hud": {
                    "window_width": 1100,
                    "window_height": 720,
                    "window_x": 100,
                    "window_y": 80,
                    "remember_window_bounds": False,
                }
            }
            with open(cfg_file, "w", encoding="utf-8") as fh:
                json.dump(initial, fh)

            app = object.__new__(jale_main.JaleApplication)
            app.config = initial
            app._window_maximized = False
            app._window_minimized = False

            with mock.patch.object(jale_main, "_config_path", return_value=cfg_file):
                app._on_window_resized(1400, 900)
                app._on_window_moved(300, 200)

            saved = json.loads(Path(cfg_file).read_text(encoding="utf-8"))
            self.assertEqual(saved["hud"]["window_width"], 1100)
            self.assertEqual(saved["hud"]["window_x"], 100)

    def test_open_browser_app_window_passes_window_position(self):
        from ui.hud_server import HUDServer, HUDStateStore
        srv = HUDServer(
            store=HUDStateStore(),
            config={
                "hud": {
                    "host": "127.0.0.1",
                    "port": 8765,
                    "window_width": 1100,
                    "window_height": 720,
                    "window_x": 150,
                    "window_y": 90,
                }
            },
            on_text_command=lambda t: None,
            on_toggle_mic=lambda: None,
        )
        with mock.patch("ui.hud_server.os.name", "nt"), \
             mock.patch("ui.hud_server.os.path.isfile", return_value=True), \
             mock.patch("ui.hud_server.subprocess.Popen") as popen_mock:
            srv.open_browser_app_window()

        popen_mock.assert_called_once()
        cmd = popen_mock.call_args[0][0]
        self.assertIn("--window-size=1100,720", cmd)
        self.assertIn("--window-position=150,90", cmd)


if __name__ == "__main__":
    unittest.main()
