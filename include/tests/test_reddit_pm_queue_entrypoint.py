import os
from pathlib import Path
import subprocess
import sys
import unittest


PROJECT_ROOT = Path(__file__).resolve().parents[2]


class RedditPmQueueEntrypointTest(unittest.TestCase):
    def testQueueCommandsRouteBeforeBroadLegacyImportsAndDbInitialization(self):
        source = (PROJECT_ROOT / "freshBot.py").read_text()
        routeOffset = source.index('"reddit-pm-dispatch"')
        self.assertLess(routeOffset, source.index("from config_util.config_util"))
        self.assertLess(routeOffset, source.index("setupDbConnection(summarybot_dbname, True)"))

    def testQueueModuleImportAvoidsBroadLegacyAndSeleniumModules(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(PROJECT_ROOT / "include")
        code = (
            "import sys; import roundup.reddit_pm_queue; "
            "forbidden=('config_util.config_util','reddit.post_to_reddit',"
            "'roundup.create_and_send_roundup','selenium'); "
            "print(','.join(name for name in forbidden if name in sys.modules))"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("", result.stdout.strip())
        self.assertEqual("", result.stderr.strip())

    def testInvalidQueueArgumentsExitBeforeLegacyImportsOrExternalConstruction(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(PROJECT_ROOT / "include")
        result = subprocess.run(
            [sys.executable, "freshBot.py", "reddit-pm-requeue", "0"],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )

        self.assertEqual(64, result.returncode)
        self.assertIn("result=validation_failure", result.stdout)
        self.assertNotIn("reader-secret", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
