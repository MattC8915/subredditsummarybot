import ast
import os
import subprocess
import sys
import unittest
from pathlib import Path


WORKTREE = Path(__file__).resolve().parents[2]
INCLUDE = WORKTREE / "include"
FLASK_API = WORKTREE / "flask-api"


class ModuleImportBoundariesTest(unittest.TestCase):
    def testPmBoundaryModulesImportWithoutStubs(self):
        modules = [
            "db.message_db_helper",
            "db.reddit_pm_delivery_db_helper",
            "db.roundup_db_helper",
            "reddit.post_to_reddit",
            "reddit.reddit_pm_transport",
            "roundup.roundup_message_renderer",
            "roundup.reddit_pm_delivery",
            "roundup.producer_observability",
            "roundup.create_and_send_roundup",
            "top_level_commands.commands",
        ]
        environment = dict(os.environ)
        environment["PYTHONPATH"] = os.pathsep.join((str(INCLUDE), str(FLASK_API)))

        for module in modules:
            completed = subprocess.run(
                [sys.executable, "-c", "import " + module],
                cwd=str(WORKTREE),
                env=environment,
                capture_output=True,
                text=True,
            )
            self.assertEqual(
                0,
                completed.returncode,
                msg="{} failed to import:\n{}{}".format(
                    module, completed.stdout, completed.stderr
                ),
            )

    def testPrefilterAndDeliveryImportsRestoreAcrossOrderings(self):
        scripts = [
            """
import importlib
import sys
import tests.test_roundup_score_prefilter
importlib.import_module("roundup.reddit_pm_delivery")
assert hasattr(sys.modules["roundup.reddit_pm_delivery"], "handoffScheduledRoundup")
""",
            """
import importlib
import sys
importlib.import_module("roundup.reddit_pm_delivery")
import tests.test_roundup_score_prefilter
assert hasattr(sys.modules["roundup.reddit_pm_delivery"], "handoffScheduledRoundup")
""",
        ]
        environment = dict(os.environ)
        environment["PYTHONPATH"] = os.pathsep.join((str(INCLUDE), str(FLASK_API)))

        for script in scripts:
            completed = subprocess.run(
                [sys.executable, "-c", script],
                cwd=str(WORKTREE),
                env=environment,
                capture_output=True,
                text=True,
            )
            self.assertEqual(
                0,
                completed.returncode,
                msg="import ordering failed:\n{}{}".format(
                    completed.stdout, completed.stderr
                ),
            )

        forbiddenImports = {
            INCLUDE / "reddit" / "reddit_pm_transport.py": ("db", "roundup"),
            INCLUDE / "roundup" / "reddit_pm_delivery.py": ("top_level_commands",),
            INCLUDE / "roundup" / "roundup_message_renderer.py": ("db", "reddit"),
            INCLUDE / "db" / "message_db_helper.py": ("reddit",),
            INCLUDE / "db" / "reddit_pm_delivery_db_helper.py": (
                "praw", "prawcore", "reddit", "requests", "urllib"
            ),
            INCLUDE / "db" / "roundup_db_helper.py": ("reddit",),
        }

        for path, forbiddenPrefixes in forbiddenImports.items():
            tree = ast.parse(path.read_text(), filename=str(path))
            importedNames = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    importedNames.extend(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    importedNames.append(node.module)
            violations = [
                name for name in importedNames
                if any(name == prefix or name.startswith(prefix + ".")
                       for prefix in forbiddenPrefixes)
            ]
            self.assertEqual([], violations, msg="{} imports {}".format(path, violations))

    def testTransportContainsNoPersistenceRetryOrSleep(self):
        path = INCLUDE / "reddit" / "reddit_pm_transport.py"
        source = path.read_text()
        self.assertNotIn("time.sleep", source)
        self.assertNotIn("executeSql", source)
        self.assertNotIn("sendMessageToRedditor", source)
        self.assertNotIn("BoundedRequestor", source)
        self.assertNotIn("BoundedHttpError", source)

    def testDeliveryStoreContainsNoPayloadLogging(self):
        source = (INCLUDE / "db" / "reddit_pm_delivery_db_helper.py").read_text()
        self.assertNotIn("logMessage", source)
        self.assertNotIn("logging.", source)
        self.assertNotIn("print(", source)


if __name__ == "__main__":
    unittest.main()
