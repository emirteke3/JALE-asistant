import unittest
from unittest.mock import patch

from core.brain import JaleBrain


class BrainConfirmationTests(unittest.TestCase):
    def create_brain(self):
        with patch.object(JaleBrain, "_detect_available_model", return_value="qwen3:4b"):
            return JaleBrain({"user_title": "Efendim"})

    def test_destructive_command_waits_for_explicit_yes(self):
        brain = self.create_brain()
        with patch("core.brain.windows_control", return_value="Kapatma zamanlandı.") as control:
            reply = brain.process("bilgisayarı kapat")
            self.assertIn("EVET", reply)
            control.assert_not_called()
            confirmed = brain.process("evet")
            control.assert_called_once_with("shutdown")
        self.assertIn("Kapatma zamanlandı", confirmed)
        self.assertIsNone(brain.pending_action)

    def test_destructive_command_can_be_cancelled(self):
        brain = self.create_brain()
        with patch("core.brain.windows_control") as control:
            reply = brain.process("bilgisayarı yeniden başlat")
            self.assertIn("EVET", reply)
            cancelled = brain.process("hayır")
            control.assert_not_called()
        self.assertIn("iptal", cancelled.lower())
        self.assertIsNone(brain.pending_action)

    def test_pending_confirmation_expires(self):
        brain = self.create_brain()
        brain.pending_action = "shutdown"
        brain.pending_action_at = 0
        reply = brain.process("evet")
        self.assertIn("zaman aşım", reply)
        self.assertIsNone(brain.pending_action)

    def test_computer_shutdown_is_not_misread_as_application_close(self):
        brain = self.create_brain()
        with patch("core.brain.windows_control") as control:
            reply = brain.process("bilgisayarı kapat")
            control.assert_not_called()
        self.assertIn("EVET", reply)
        self.assertEqual(brain.pending_action, "shutdown")

    def test_app_launch_command_is_routed_without_llm(self):
        brain = self.create_brain()
        with patch("core.brain.windows_control", return_value="Chrome açılıyor.") as control:
            reply = brain.process("chrome aç")
        control.assert_called_once_with("open_app", "chrome")
        self.assertIn("Chrome açılıyor", reply)

    def test_file_open_command_is_routed_without_llm(self):
        brain = self.create_brain()
        with patch("core.brain.windows_control", return_value="Dosya açılıyor.") as control:
            reply = brain.process(r'dosyayı aç "C:\Users\Me\test.pdf"')
        control.assert_called_once_with("open_file", r"C:\Users\Me\test.pdf")
        self.assertIn("Dosya açılıyor", reply)

    def test_file_close_command_is_routed_without_llm(self):
        brain = self.create_brain()
        with patch("core.brain.windows_control", return_value="Dosya penceresi kapatma isteği gönderildi.") as control:
            reply = brain.process(r'dosyayı kapat "C:\Users\Me\test.pdf"')
        control.assert_called_once_with("close_file", r"C:\Users\Me\test.pdf")
        self.assertIn("kapatma isteği", reply)

    def test_folder_shortcut_is_not_misread_as_an_app_name(self):
        brain = self.create_brain()
        with patch("core.brain.windows_control", return_value="İndirilenler açılıyor.") as control:
            reply = brain.process("indirilenler klasörünü aç")
        control.assert_called_once_with("open_folder", "indirilenler")
        self.assertIn("İndirilenler açılıyor", reply)

    def test_turkish_app_suffix_is_normalized_when_closing(self):
        brain = self.create_brain()
        with patch("core.brain.windows_control", return_value="chrome.exe kapatılıyor.") as control:
            brain.process("Chrome'u kapat")
        control.assert_called_once_with("close_app", "Chrome")


if __name__ == "__main__":
    unittest.main()
