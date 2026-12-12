import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from core import desktop_manager as dm


class DesktopManagerTests(unittest.TestCase):
    def test_app_aliases_resolve_to_windows_executables(self):
        self.assertEqual(dm.resolve_app_target("chrome"), "chrome.exe")
        self.assertEqual(dm.resolve_app_target("hesap makinesini"), "calc.exe")
        self.assertEqual(dm.resolve_app_target("ayarlar"), "ms-settings:")

    def test_app_target_rejects_shell_metacharacters(self):
        with self.assertRaises(ValueError):
            dm.resolve_app_target("notepad.exe & calc.exe")

    def test_list_directory_returns_sorted_real_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "b.txt").write_text("hello", encoding="utf-8")
            (root / "A Folder").mkdir()
            result = dm.list_directory(tmp)
        self.assertTrue(result["ok"])
        self.assertEqual([i["name"] for i in result["items"]], ["A Folder", "b.txt"])
        self.assertEqual(result["items"][1]["size"], 5)

    def test_create_folder_and_reject_invalid_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = dm.create_folder(tmp, "Yeni Klasör")
            invalid = dm.create_folder(tmp, "bad/name")
            self.assertTrue(result["ok"])
            self.assertTrue(Path(result["path"]).is_dir())
            self.assertFalse(invalid["ok"])

    def test_rename_copy_and_move_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_dir = root / "source"
            copy_dir = root / "copy"
            move_dir = root / "move"
            source_dir.mkdir(); copy_dir.mkdir(); move_dir.mkdir()
            original = source_dir / "report.txt"
            original.write_text("JALE", encoding="utf-8")
            renamed = dm.rename_path(str(original), "report-renamed.txt")
            self.assertTrue(renamed["ok"])
            copied = dm.transfer_path(renamed["path"], str(copy_dir), move=False)
            self.assertTrue(copied["ok"])
            self.assertEqual(Path(copied["path"]).read_text(encoding="utf-8"), "JALE")
            moved = dm.transfer_path(renamed["path"], str(move_dir), move=True)
            self.assertTrue(moved["ok"])
            self.assertFalse(Path(renamed["path"]).exists())
            self.assertTrue(Path(moved["path"]).exists())

    def test_recycle_refuses_protected_system_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "protected.txt"
            target.write_text("keep", encoding="utf-8")
            with patch.object(dm, "_is_protected_system_path", return_value=True):
                result = dm.recycle_path(str(target))
        self.assertFalse(result["ok"])
        self.assertIn("gönderilemez", result["error"].lower())

    def test_recycle_uses_send2trash_not_permanent_unlink(self):
        calls = []
        fake_module = types.ModuleType("send2trash")
        fake_module.send2trash = lambda path: calls.append(path)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "safe.txt"
            target.write_text("safe", encoding="utf-8")
            with patch.dict(sys.modules, {"send2trash": fake_module}):
                result = dm.recycle_path(str(target))
            self.assertTrue(result["ok"])
            self.assertEqual(calls, [str(target.resolve())])
            self.assertTrue(target.exists(), "mock recycle-bin move must not permanently delete the file")

    def test_close_file_action_delegates_to_safe_window_close(self):
        with patch.object(dm, "close_file_window", return_value={"ok": True, "message": "Kapatma isteği gönderildi."}) as closer:
            result = dm.desktop_action({"action": "close_file", "path": r"C:\Users\Me\report.pdf"})
        closer.assert_called_once_with(r"C:\Users\Me\report.pdf")
        self.assertTrue(result["ok"])

    def test_desktop_action_is_allow_listed(self):
        result = dm.desktop_action({"action": "run_shell", "command": "whoami"})
        self.assertFalse(result["ok"])

    def test_open_app_uses_no_shell(self):
        with patch.object(dm, "resolve_app_target", return_value="notepad.exe"), \
             patch.object(dm.os, "name", "nt"), patch.object(dm.subprocess, "Popen") as popen:
            result = dm.open_app("not defteri")
        self.assertTrue(result["ok"])
        popen.assert_called_once_with(["notepad.exe"], shell=False, close_fds=True)


if __name__ == "__main__":
    unittest.main()
