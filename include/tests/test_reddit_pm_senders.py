"""Offline sender identity contracts. No credential files or network."""
import importlib
import importlib.util
from unittest.mock import patch
import unittest


class SenderSelectionTest(unittest.TestCase):
    def senders(self):
        self.assertIsNotNone(importlib.util.find_spec("reddit_pm_senders"),
                             "pure durable sender module is required")
        return importlib.import_module("reddit_pm_senders")

    def testRandomChoiceUsesCanonicalEnabledSet(self):
        module = self.senders()
        senders = module.REDDIT_PM_SENDERS
        with patch.object(module.random, "choice", return_value=senders[1]) as choose:
            self.assertEqual(senders[1], module.chooseRedditPmRecipientSender(reversed(senders)))
            choose.assert_called_once_with(senders)
        self.assertEqual(senders[0], module.chooseRedditPmRecipientSender(senders[:1]))
        for invalid in ([], ["other"], [senders[0], senders[0]]):
            with self.assertRaises(ValueError):
                module.chooseRedditPmRecipientSender(invalid)

    def testSecondCredentialsAreCompleteExplicitAndLazy(self):
        module = self.senders()
        self.assertTrue(hasattr(module, "getRedditPmSenderCredentials"))
        env = {"SUMMARYBOT_DELIVERY_" + name: "fake-" + name
               for name in ("CLIENT_ID", "CLIENT_SECRET", "PASSWORD", "USER_AGENT")}
        env["SUMMARYBOT_DELIVERY_USERNAME"] = "summarybot-delivery"
        with patch.dict("sys.modules", {"util.Const": None}):
            result = module.getRedditPmSenderCredentials("summarybot-delivery", env)
            self.assertEqual({"clientId": "fake-CLIENT_ID", "clientSecret": "fake-CLIENT_SECRET",
                              "username": "summarybot-delivery", "password": "fake-PASSWORD",
                              "userAgent": "fake-USER_AGENT"}, result)
            for name in env:
                for value in (None, "", "  "):
                    incomplete = dict(env, **{name: value})
                    with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                        module.getRedditPmSenderCredentials("summarybot-delivery", incomplete)
            with self.assertRaises(ValueError):
                module.getRedditPmSenderCredentials("summarybot-delivery", dict(
                    env, SUMMARYBOT_DELIVERY_USERNAME="subredditsummarybot"))
            for invalid in (None, "", "unknown"):
                with self.assertRaises(ValueError):
                    module.getRedditPmSenderCredentials(invalid, env)

    def testPurePolicyImportAndSecondResolverNeverLoadLegacyConfig(self):
        import os
        import subprocess
        import sys
        script = '''
import sys
sys.modules["util"] = None
from reddit_pm_senders import getEnabledRedditPmSenders, chooseRedditPmRecipientSender, getRedditPmSenderCredentials
assert getEnabledRedditPmSenders({}) == ("subredditsummarybot",)
assert chooseRedditPmRecipientSender(("summarybot-delivery",)) == "summarybot-delivery"
env = {"SUMMARYBOT_DELIVERY_" + key: "fake" for key in ("CLIENT_ID", "CLIENT_SECRET", "PASSWORD", "USER_AGENT")}
env["SUMMARYBOT_DELIVERY_USERNAME"] = "summarybot-delivery"
assert getRedditPmSenderCredentials("summarybot-delivery", env)["username"] == "summarybot-delivery"
'''
        result = subprocess.run([sys.executable, "-c", script],
                                env=dict(os.environ), capture_output=True, text=True, timeout=10)
        self.assertEqual(0, result.returncode, result.stderr)

    def testOriginalCredentialsUseLazyLegacyConstants(self):
        from types import SimpleNamespace
        module = self.senders()
        fake = SimpleNamespace(SUMMARYBOT_CLIENT_ID="fake-client", SUMMARYBOT_CLIENT_SECRET="fake-secret",
                               SUMMARY_BOT_USERNAME="subredditsummarybot", SUMMARY_BOT_PASSWORD="fake-password",
                               SUMMARYBOT_USER_AGENT="fake-agent")
        import util
        with patch.object(util, "Const", fake, create=True):
            self.assertEqual({"clientId": "fake-client", "clientSecret": "fake-secret",
                              "username": "subredditsummarybot", "password": "fake-password",
                              "userAgent": "fake-agent"},
                             module.getRedditPmSenderCredentials("subredditsummarybot", {}))
            fake.SUMMARY_BOT_PASSWORD = None
            with self.assertRaises(ValueError):
                module.getRedditPmSenderCredentials("subredditsummarybot", {})

    def testDefaultOnlyOriginalAndExplicitAllowlist(self):
        module = self.senders()
        original = "subredditsummarybot"
        second = "summarybot-delivery"
        self.assertEqual((original,), module.getEnabledRedditPmSenders({}))
        self.assertEqual((original, second), module.getEnabledRedditPmSenders({
            "REDDIT_PM_ENABLED_SENDERS": second + ", " + original}))
        self.assertEqual((second,), module.getEnabledRedditPmSenders({
            "REDDIT_PM_ENABLED_SENDERS": second}))
        for value in ("", " ", original + ",", "unknown", original + "," + original):
            with self.subTest(value=value), self.assertRaises(ValueError):
                module.getEnabledRedditPmSenders({"REDDIT_PM_ENABLED_SENDERS": value})
