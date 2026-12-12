import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class PackagingConfigTests(unittest.TestCase):
    def test_requirements_use_pygame_ce_not_legacy_pygame(self):
        requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertRegex(requirements, r"(?m)^pygame-ce==2\.5\.8$")
        self.assertNotRegex(requirements, r"(?m)^pygame(?:[<=>~!]|$)")

    def test_exe_builder_forces_binary_wheel(self):
        script = (ROOT / "scripts" / "exe_olustur.bat").read_text(encoding="utf-8")
        self.assertIn("--only-binary=:all:", script)
        self.assertIn("pygame-ce==2.5.8", script)
        self.assertIn("hazir pygame-ce wheel", script)
        self.assertNotIn("Bu betik Windows uzerinde calistirilmalidir", script)

    def test_pyinstaller_version_support_is_current(self):
        requirements = (ROOT / "requirements-build.txt").read_text(encoding="utf-8")
        self.assertRegex(requirements, r"pyinstaller>=6\.22\.3,<7")

    def test_spec_collects_import_package_name(self):
        spec = (ROOT / "JALE.spec").read_text(encoding="utf-8")
        self.assertIn('"pygame"', spec)

    def test_install_and_repair_scripts_use_community_edition(self):
        install = (ROOT / "scripts" / "kurulum.bat").read_text(encoding="utf-8")
        repair = (ROOT / "scripts" / "kutuphane_duzelt.bat").read_text(encoding="utf-8")
        for script in (install, repair):
            self.assertIn("pygame-ce==2.5.8", script)
            self.assertIn("--only-binary=:all:", script)


if __name__ == "__main__":
    unittest.main()
