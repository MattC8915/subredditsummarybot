import ast
import datetime
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from util import Const


class MailDeliveryDateTest(unittest.TestCase):
    def testUsesConfiguredNewYorkCalendarDate(self):
        instant = datetime.datetime(2026, 7, 20, 3, 30, tzinfo=datetime.timezone.utc)

        class FixedDateTime(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return instant.astimezone(tz)

        with patch("util.Const.datetime.datetime", FixedDateTime):
            deliveryDate = Const.getEmailDeliveryDate()

        self.assertEqual(datetime.date(2026, 7, 19), deliveryDate)

    def testFallbackRejectsUnknownTimezone(self):
        with patch.object(Const, "_ZoneInfo", return_value=None):
            with self.assertRaises(KeyError):
                Const.ZoneInfo("Unknown/Timezone")

    def testUsesDateutilFallbackWhenZoneinfoIsUnavailable(self):
        script = """
import importlib.abc

import sys


class BlockZoneInfo(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "zoneinfo":
            raise ModuleNotFoundError("simulated zoneinfo absence")
        return None


sys.meta_path.insert(0, BlockZoneInfo())
from util import Const

assert Const.ZoneInfo("America/New_York") is not None
try:
    Const.ZoneInfo("Unknown/Timezone")
except KeyError:
    pass
else:
    raise AssertionError("unknown timezone was accepted")
"""
        projectRoot = Path(__file__).resolve().parents[2]
        environment = os.environ.copy()
        environment["PYTHONPATH"] = os.pathsep.join((
            str(projectRoot / "include"),
            str(projectRoot / "flask-api"),
        ))
        completed = subprocess.run(
            [sys.executable, "-c", script],
            cwd=projectRoot,
            env=environment,
            capture_output=True,
            text=True,
        )
        self.assertEqual(0, completed.returncode, completed.stderr)

    def testCapturedDeliveryDateFlowsThroughGenerationCommands(self):
        projectRoot = Path(__file__).resolve().parents[2]
        expectedCalls = {
            projectRoot / "freshBot.py": {"sendDailyMail", "sendWeeklyMail"},
            projectRoot / "include/top_level_commands/commands.py": {"createRoundups"},
            projectRoot / "include/roundup/create_and_send_roundup.py": {"persistRoundupPosts"},
        }

        for sourcePath, functionNames in expectedCalls.items():
            tree = ast.parse(sourcePath.read_text())
            callsWithDeliveryDate = set()
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                    continue
                if any(keyword.arg == "deliveryDate" for keyword in node.keywords):
                    callsWithDeliveryDate.add(node.func.id)

            self.assertTrue(functionNames.issubset(callsWithDeliveryDate), sourcePath)


if __name__ == "__main__":
    unittest.main()
