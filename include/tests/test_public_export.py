"""Export safety contracts; never display literal configuration values."""
import ast
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]


class PublicExportTest(unittest.TestCase):
    def test_no_mirror_runtime_or_private_tooling(self):
        forbidden = ("getMirrorbotReddit", "getDingDongReddit",
                     "MIRRORBOT_USERNAME", "MIRROR_CLIENT_SECRET",
                     "DINGDONG_CLIENT_SECRET", "runMirrorbot", "_unusedLegacyMirrors")
        for path in [ROOT / "freshBot.py"] + list((ROOT / "include").rglob("*.py")):
            if "tests" in path.parts:
                continue
            text = path.read_text()
            for name in forbidden:
                self.assertFalse(name in text, str(path.relative_to(ROOT)) + ": forbidden runtime symbol")
            for node in ast.walk(ast.parse(text)):
                if isinstance(node, ast.ImportFrom):
                    self.assertFalse((node.module or "").startswith(("gather", "one_off")), str(path.relative_to(ROOT)))
        self.assertFalse((ROOT / "include/gather").exists())
        self.assertFalse((ROOT / "include/roundup/music_mirrors.py").exists())
        self.assertFalse((ROOT / "include/roundup/gather_more_info.py").exists())

    def test_no_embedded_credentials_or_owner_config(self):
        tree = ast.parse((ROOT / "include/util/Const.py").read_text())
        assignments = {getattr(n.targets[0], "id", ""): n.value for n in tree.body if isinstance(n, ast.Assign)}
        for name in ("SUMMARYBOT_CLIENT_ID", "SUMMARYBOT_CLIENT_SECRET", "SUMMARY_BOT_PASSWORD",
                     "EMAIL_USERNAME", "EMAIL_WORD", "summarybot_password", "OPERATOR_REDDIT_USERNAME"):
            value = assignments.get(name)
            self.assertIsNotNone(value, name + ": missing environment configuration")
            self.assertFalse(isinstance(value, ast.Constant), name + ": literal credential/owner config")
        self.assertFalse((ROOT / "include/emails/credentials.json").exists())
        self.assertFalse((ROOT / "include/emails/token.pickle").exists())

    def test_environment_configuration(self):
        env = {"PATH": os.environ["PATH"], "HOME": str(ROOT), "PYTHONPATH": str(ROOT / "include"),
               "SUMMARYBOT_CLIENT_ID": "example-client", "SUMMARYBOT_CLIENT_SECRET": "example-secret",
               "SUMMARYBOT_PASSWORD": "example-password", "SUMMARYBOT_USERNAME": "example_bot",
               "OPERATOR_REDDIT_USERNAME": "example_operator", "RRDB_PASSWORD": "example-db",
               "PYTHONDONTWRITEBYTECODE": "1"}
        script = '''from util import Const
assert Const.SUMMARYBOT_CLIENT_ID == 'example-client'
assert Const.SUMMARYBOT_CLIENT_SECRET == 'example-secret'
assert Const.SUMMARY_BOT_PASSWORD == 'example-password'
assert Const.SUMMARY_BOT_USERNAME == 'example_bot'
assert Const.OPERATOR_REDDIT_USERNAME == 'example_operator'
assert Const.summarybot_password == 'example-db'
assert Const.BASE_PATH.startswith(__import__('os').environ['HOME'])
'''
        result = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env=env, capture_output=True)
        self.assertEqual(0, result.returncode, "environment-backed configuration smoke failed")


if __name__ == "__main__":
    unittest.main()
