"""Guard the catalog shared by the application and the import dashboard."""
import ast
import json
from pathlib import Path
import re
import unittest

from build_release import project_metadata


SOURCE = Path(__file__).resolve().parent


class LocalizationTests(unittest.TestCase):
    def setUp(self):
        self.catalogs = json.loads((SOURCE / "Localizations.json").read_text(encoding="utf-8"))

    def test_native_strings_are_present_in_every_language(self):
        used = set()
        for filename in ("ImporterAppMenu.swift", "ImporterLauncher.swift", "ImporterPrerequisites.swift",
                         "ImporterInstallation.swift", "ImporterProgress.swift", "SDPhotoSelection.swift"):
            used.update(re.findall(r'L\("([^"\n]+)"', (SOURCE / filename).read_text(encoding="utf-8")))
        self.assertEqual(set(self.catalogs), {"en", "fr", "de"})
        for translations in self.catalogs.values():
            self.assertLessEqual(used, set(translations))
            for key, translation in translations.items():
                self.assertEqual(key.count("%@"), translation.count("%@"), key)

    def test_import_events_are_localized(self):
        events = set()
        for filename in ("importer.py", "importer_progress.py", "sd_import.py"):
            code = ast.parse((SOURCE / filename).read_text(encoding="utf-8"))
            for node in ast.walk(code):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr in {"phase", "activity"} and node.args):
                    pending = [node.args[0]]
                    while pending:
                        value = pending.pop()
                        if isinstance(value, ast.IfExp):
                            pending.extend([value.body, value.orelse])
                        elif isinstance(value, ast.Constant) and isinstance(value.value, str):
                            events.add(value.value)
        for translations in self.catalogs.values():
            self.assertLessEqual(events, set(translations))

    def test_about_version_and_project_links(self):
        info = project_metadata()
        self.assertEqual(info["version"], info["build"])
        if source := info.get("projectURL"):
            self.assertTrue(source.startswith("https://github.com/"))
            self.assertTrue(info["licenseURL"].startswith(source + "/"))


if __name__ == "__main__":
    unittest.main()
