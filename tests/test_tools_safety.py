import unittest
from unittest.mock import patch

from core import tools


class ToolSafetyTests(unittest.TestCase):
    def test_windows_only_command_refuses_to_claim_success_off_windows(self):
        with patch.object(tools.os, "name", "posix"):
            result = tools.windows_control("shutdown")
        self.assertIn("yalnızca Windows", result)

    def test_open_url_rejects_non_http_protocols(self):
        result = tools.windows_control("open_url", "javascript:alert(1)")
        self.assertIn("güvenli değil", result)

    def test_open_url_accepts_https_without_executing_shell(self):
        with patch.object(tools.webbrowser, "open", return_value=True) as opened:
            result = tools.windows_control("open_url", "example.com")
        opened.assert_called_once_with("https://example.com", new=2)
        self.assertIn("https://example.com", result)

    def test_close_app_maps_windows_settings_to_its_process_name(self):
        from types import SimpleNamespace
        fake_psutil = SimpleNamespace(process_iter=lambda _attrs: [])
        with patch("core.tools.os", SimpleNamespace(name="nt")), patch.object(tools, "psutil", fake_psutil):
            result = tools.windows_control("close_app", "ayarlar")
        self.assertIn("SystemSettings.exe", result)

    def test_close_app_blocks_critical_process_names(self):
        with patch.object(tools.os, "name", "nt"):
            result = tools.windows_control("close_app", "lsass")
        self.assertIn("kritik", result.lower())

    def test_open_app_delegates_to_local_desktop_manager(self):
        from types import SimpleNamespace
        with patch("core.tools.os", SimpleNamespace(name="nt")), \
             patch("core.tools.desktop_open_app", return_value={"ok": True, "message": "Uygulama başlatıldı."}) as opener:
            result = tools.windows_control("open_app", "not defteri")
        opener.assert_called_once_with("not defteri")
        self.assertIn("başlatıldı", result)

    def test_app_target_rejects_shell_metacharacters_before_launch(self):
        from core.desktop_manager import resolve_app_target
        with self.assertRaises(ValueError):
            resolve_app_target("notepad.exe & calc.exe")

    def test_internet_check_does_not_change_global_socket_timeout(self):
        before = tools.socket.getdefaulttimeout()
        with patch.object(tools.socket, "socket") as socket_factory:
            fake_socket = socket_factory.return_value.__enter__.return_value
            fake_socket.connect.side_effect = OSError("blocked")
            self.assertFalse(tools.check_internet(timeout=0.1))
        self.assertEqual(tools.socket.getdefaulttimeout(), before)

    def test_telemetry_marks_missing_gpu_sensor_as_unavailable_not_zero(self):
        with patch.object(tools, "check_internet", return_value=False), \
             patch.object(tools, "get_gpu_info", return_value={"available": False, "name": "Algılanamadı", "load": None, "temp": None, "sensor": None}):
            data = tools.get_live_telemetry()
        self.assertFalse(data["gpu_available"])
        self.assertIsNone(data["gpu_load"])
        self.assertIsNone(data["gpu_temp"])

    def test_telemetry_exposes_sensor_availability_flags(self):
        with patch.object(tools, "check_internet", return_value=False), \
             patch.object(tools, "get_gpu_info", return_value={"available": True, "name": "Test GPU", "load": 42, "temp": 55, "sensor": "test"}):
            data = tools.get_live_telemetry()
        self.assertIn("cpu_available", data)
        self.assertIn("ram_available", data)
        self.assertIn("disk_available", data)
        self.assertEqual(data["gpu_load"], 42)


if __name__ == "__main__":
    unittest.main()
