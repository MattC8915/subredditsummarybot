"""Sender-aware transport construction with entirely fake credentials/HTTP."""
import unittest
from unittest.mock import patch, Mock

from reddit import reddit_pm_transport as transport
from tests.test_reddit_pm_attempt import RecordingSession


class SenderTransportTest(unittest.TestCase):
    def testFactoryUsesExplicitSenderCredentialsAndComposeGate(self):
        self.assertTrue(hasattr(transport, "createRedditPmClientForSender"))
        credentials = dict(clientId="fake-working-app", clientSecret="fake-secret",
                           username="summarybot-delivery", password="fake-password",
                           userAgent="fake sender test")
        session = RecordingSession()
        gate = Mock(return_value=True)
        with patch("reddit_pm_senders.getRedditPmSenderCredentials", return_value=credentials) as resolver:
            client = transport.createRedditPmClientForSender(
                "summarybot-delivery", beforeCompose=gate, session=session, timeout=9)
        resolver.assert_called_once_with("summarybot-delivery")
        self.assertEqual("summarybot-delivery", client.reddit.config.username)
        self.assertEqual("fake-working-app", client.reddit.config.client_id)
        self.assertIs(client.composeGate.beforeCompose, gate)
        self.assertEqual(9, client.reddit.config.timeout)
        result = transport.attemptRedditPm(transport.RedditPmPayload("reader", "subject", "body"), client)
        self.assertEqual(transport.accepted, result.outcome)
        gate.assert_called_once_with(mayHaveSent=False)

    def testFactoryNeverPermitsNoneCredentialFallback(self):
        credentials = dict(clientId="fake-working-app", clientSecret="fake-secret",
                           username="summarybot-delivery", password="fake-password",
                           userAgent="fake sender test")
        for key in credentials:
            with self.subTest(key=key), \
                    patch("reddit_pm_senders.getRedditPmSenderCredentials",
                          return_value=dict(credentials, **{key: None})), \
                    patch.object(transport.praw, "Reddit") as reddit:
                with self.assertRaises(ValueError):
                    transport.createRedditPmClientForSender("summarybot-delivery")
                reddit.assert_not_called()

    def testFactoryRejectsUnknownSenderBeforeResolvingOrConstructing(self):
        self.assertTrue(hasattr(transport, "createRedditPmClientForSender"))
        with patch("reddit_pm_senders.getRedditPmSenderCredentials") as resolver, \
                patch.object(transport.praw, "Reddit") as reddit:
            for key in (None, "", "other"):
                with self.assertRaises(ValueError):
                    transport.createRedditPmClientForSender(key)
        resolver.assert_not_called()
        reddit.assert_not_called()
