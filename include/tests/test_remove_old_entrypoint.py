import os
import pathlib
import subprocess
import sys
import tempfile
import unittest


PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[2]


class RemoveOldEntrypointTest(unittest.TestCase):
    def testFreshBotRemoveOldIsInactiveWithoutHeavyImports(self):
        env = os.environ.copy()
        env.pop("SUMMARYBOT_REMOVEOLD_MODE", None)
        env["PYTHONPATH"] = str(PROJECT_ROOT / "include")

        result = subprocess.run(
            [sys.executable, "freshBot.py", "removeold"],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn('"mode": "inactive"', result.stdout)
        self.assertNotIn("mhub_const", result.stderr)




if __name__ == "__main__":
    unittest.main()
