"""Persistence-free PM diagnostics tests; all transport I/O is fake."""

import configparser
import json
import logging
import sys
import types
import unittest
from unittest.mock import patch

import requests
from praw.config import Config
from praw.exceptions import APIException
from prawcore import RequestException


fakeConst = types.ModuleType("util.Const")
fakeConst.__dict__.update(
    SUMMARYBOT_CLIENT_ID="default-public-client",
    SUMMARYBOT_CLIENT_SECRET="default-secret-sentinel",
    SUMMARY_BOT_USERNAME="default-bot",
    SUMMARY_BOT_PASSWORD="default-password-sentinel",
    SUMMARYBOT_USER_AGENT="diagnostics-test",
)
with patch.dict(sys.modules, {"util.Const": fakeConst}), \
        patch("socket.socket.connect", side_effect=AssertionError("Network forbidden")), \
        patch("requests.Session.request", side_effect=AssertionError("HTTP forbidden")):
    from reddit import reddit_pm_transport as transport


class FakeReddit:
    def __init__(self, response=None, error=None):
        self.config = types.SimpleNamespace(
            username="configured-bot", client_id="public-client-id",
            password="password-sentinel", client_secret="secret-sentinel",
        )
        self.auth = types.SimpleNamespace(limits={
            "used": 4, "remaining": 996, "reset_timestamp": 1700000600,
        })
        self.calls = []
        self.response = response if response is not None else {"json": {"errors": []}}
        self.error = error

    def request(self, **kwargs):
        self.calls.append(kwargs)
        if isinstance(self.auth, types.SimpleNamespace) and isinstance(self.auth.limits, dict):
            self.auth.limits.update(used=5, remaining=995)
        if self.error is not None:
            raise self.error
        return self.response


def isolatedPrawConfig():
    config = configparser.ConfigParser()
    config.read_dict({"DEFAULT": {
        "comment_kind": "t1", "redditor_kind": "t2", "submission_kind": "t3",
        "message_kind": "t4", "subreddit_kind": "t5", "trophy_kind": "t6",
        "oauth_url": "https://oauth.reddit.com", "reddit_url": "https://www.reddit.com",
    }})
    return config


class RecordingSession:
    def __init__(self, status=200, body=b'{"json":{"errors":[]}}'):
        self.headers = {}
        self.calls = []
        self.status = status
        self.body = body

    def request(self, method, url, **kwargs):
        self.calls.append((method, url))
        response = requests.Response()
        response.url = url
        response.headers.update({"content-type": "application/json"})
        if url.endswith("/api/v1/access_token"):
            response.status_code = 200
            response._content = (b'{"access_token":"access-token-sentinel",'
                                 b'"token_type":"bearer","expires_in":3600,"scope":"privatemessages"}')
        elif url.endswith("/api/compose"):
            response.status_code = self.status
            response._content = self.body
            response.headers.update({
                "x-ratelimit-used": "5", "x-ratelimit-remaining": "995",
                "x-ratelimit-reset": "600", "Retry-After": "23",
            })
        else:
            raise AssertionError("Unexpected extra HTTP request")
        return response


class RedditPmDiagnosticsTest(unittest.TestCase):
    def setUp(self):
        self.payload = transport.RedditPmPayload(
            "recipient-sentinel", "subject-sentinel", "body-sentinel"
        )
        self.enterPatch(patch("socket.socket.connect", side_effect=AssertionError("Network forbidden")))
        self.enterPatch(patch("requests.Session.request", side_effect=AssertionError("HTTP forbidden")))
        self.enterPatch(patch.object(Config, "CONFIG", isolatedPrawConfig()))
        self.enterPatch(patch.dict("os.environ", {}, clear=True))
        self.enterPatch(patch.object(transport, "Const", fakeConst))

    def enterPatch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def testAllRawProviderErrorsAreLoggedWithoutChangingClassification(self):
        expected = [
            {"code": "VALIDATION_ERRORS", "message": "The value cannot be accepted", "field": "text"},
            {"code": "SECOND_ERROR", "message": 'Second line\nwith "quotes"', "field": "subject"},
        ]
        forms = (
            [[e["code"], e["message"], e["field"]] for e in expected],
            [tuple(e[k] for k in ("code", "message", "field")) for e in expected],
            [dict(error_type=e["code"], message=e["message"], field=e["field"]) for e in expected],
            [dict(reason=e["code"], explanation=e["message"], field=e["field"]) for e in expected],
        )
        for errors in forms:
            with self.subTest(errors=errors):
                reddit = FakeReddit(response={"json": {"errors": errors}})
                with self.assertLogs(transport.loggerName, level=logging.INFO) as captured:
                    result = transport.attemptRedditPm(self.payload, transport.PrawRedditPmClient(reddit))
                self.assertEqual(transport.RedditPmAttemptResult(transport.transient, "reddit_api_error"), result)
                self.assertEqual(1, len(reddit.calls))
                self.assertEqual(1, len(captured.records))
                line = captured.records[0].getMessage()
                self.assertIn(" providerErrors=", line)
                self.assertEqual(expected, json.loads(line.split(" providerErrors=", 1)[1]))
                self.assertNotIn("\n", line)
                for value in self.payload:
                    self.assertNotIn(value, line)

    def testAllSdkProviderErrorsAreLoggedAndMixedErrorsRemainUncertain(self):
        errors = [["RATELIMIT", "Try again in 2 minutes", "ratelimit"],
                  ["VALIDATION_ERRORS", "The value cannot be accepted", "text"]]
        reddit = FakeReddit(error=APIException(errors))
        with self.assertLogs(transport.loggerName, level=logging.INFO) as captured:
            result = transport.attemptRedditPm(self.payload, transport.PrawRedditPmClient(reddit))
        self.assertEqual(transport.RedditPmAttemptResult(transport.transient, "reddit_api_error"), result)
        self.assertEqual(1, len(reddit.calls))
        line = captured.records[0].getMessage()
        self.assertIn(" providerErrors=", line)
        self.assertEqual([dict(zip(("code", "message", "field"), e)) for e in errors],
                         json.loads(line.split(" providerErrors=", 1)[1]))

    def testMissingProviderFieldsAreRetainedWithoutInventingValues(self):
        reddit = FakeReddit(response={"json": {"errors": [["UNKNOWN"], {}, "SCALAR_ERROR"]}})
        with self.assertLogs(transport.loggerName, level=logging.INFO) as captured:
            result = transport.attemptRedditPm(self.payload, transport.PrawRedditPmClient(reddit))
        self.assertEqual(transport.transient, result.outcome)
        line = captured.records[0].getMessage()
        self.assertIn(" providerErrors=", line)
        self.assertEqual([{"code": "UNKNOWN", "message": None, "field": None},
                          {"code": None, "message": None, "field": None},
                          {"code": "SCALAR_ERROR", "message": None, "field": None}],
                         json.loads(line.split(" providerErrors=", 1)[1]))

    def testProviderDetailsCannotAffectOutcomeOrLeakIntoNextAttempt(self):
        reddit = FakeReddit(response={"json": {"errors": [["VALIDATION_ERRORS", "rejected", "text"]]}})
        client = transport.PrawRedditPmClient(reddit)
        with patch.object(transport, "_providerErrorDetails", side_effect=RuntimeError("diagnostic failed")):
            result = transport.attemptRedditPm(self.payload, client)
        self.assertEqual(transport.RedditPmAttemptResult(transport.transient, "reddit_api_error", None, None), result)
        with self.assertLogs(transport.loggerName, level=logging.INFO) as captured:
            transport.attemptRedditPm(self.payload, client)
            reddit.response = {"json": {"errors": []}}
            accepted = transport.attemptRedditPm(self.payload, client)
        self.assertEqual(transport.accepted, accepted.outcome)
        self.assertEqual(3, len(reddit.calls))
        self.assertEqual([], json.loads(captured.records[-1].getMessage().split(" providerErrors=", 1)[1]))
        self.assertNotIn("VALIDATION_ERRORS", captured.records[-1].getMessage())

    def testAcceptedLogsQuotaSnapshotsIdentityAndMonotonicDuration(self):
        reddit = FakeReddit()
        client = transport.PrawRedditPmClient(reddit)

        with self.assertLogs(transport.loggerName, level=logging.INFO) as captured, \
                patch("time.monotonic", side_effect=[10.0, 12.5]):
            result = transport.attemptRedditPm(self.payload, client=client)

        self.assertEqual(transport.RedditPmAttemptResult(transport.accepted, "accepted", None, None), result)
        self.assertEqual(1, len(reddit.calls))
        self.assertEqual(1, len(captured.records))
        message = captured.records[0].getMessage()
        self.assertIn("outcome=accepted reason=accepted", message)
        self.assertIn("username=configured-bot clientId=public-client-id", message)
        self.assertIn("elapsedSeconds=2.500", message)
        self.assertIn("quotaBefore={'used': 4, 'remaining': 996, 'reset_timestamp': 1700000600}", message)
        self.assertIn("quotaAfter={'used': 5, 'remaining': 995, 'reset_timestamp': 1700000600}", message)

    def testMissingOrUnavailableQuotaCannotChangeAcceptedResult(self):
        class FailingAuth:
            @property
            def limits(self):
                raise RuntimeError("quota-secret-sentinel")

        for auth in (None, types.SimpleNamespace(limits=None), FailingAuth()):
            with self.subTest(authType=type(auth).__name__):
                reddit = FakeReddit()
                reddit.auth = auth
                with self.assertLogs(transport.loggerName, level=logging.INFO) as captured:
                    result = transport.attemptRedditPm(
                        self.payload, client=transport.PrawRedditPmClient(reddit)
                    )
                self.assertEqual(transport.accepted, result.outcome)
                self.assertEqual(1, len(reddit.calls))
                message = captured.records[0].getMessage()
                self.assertIn("username=configured-bot clientId=public-client-id", message)
                self.assertIn("quotaBefore={'used': None, 'remaining': None, 'reset_timestamp': None}", message)
                self.assertIn("quotaAfter={'used': None, 'remaining': None, 'reset_timestamp': None}", message)
                self.assertNotIn("quota-secret-sentinel", message)

    def testClientWithoutPrawStillSendsOnce(self):
        calls = []

        def sendMessage(payload):
            calls.append(payload)
            return {"json": {"errors": []}}

        with self.assertLogs(transport.loggerName, level=logging.INFO) as captured:
            result = transport.attemptRedditPm(
                self.payload, client=types.SimpleNamespace(sendMessage=sendMessage)
            )
        self.assertEqual(transport.accepted, result.outcome)
        self.assertEqual([self.payload], calls)
        self.assertIn("username=None clientId=None", captured.records[0].getMessage())

    def testUnexpectedExceptionsPropagateWithFinalQuotaAndDuration(self):
        errors = (
            RuntimeError("exception-secret-sentinel"),
            RequestException(RuntimeError("exception-secret-sentinel"), (), {}),
        )
        for error in errors:
            with self.subTest(errorType=type(error).__name__):
                reddit = FakeReddit(error=error)
                with self.assertLogs(transport.loggerName, level=logging.ERROR) as captured, \
                        patch("time.monotonic", side_effect=[20.0, 23.25]), \
                        self.assertRaises(type(error)) as raised:
                    transport.attemptRedditPm(
                        self.payload, client=transport.PrawRedditPmClient(reddit)
                    )
                self.assertIs(error, raised.exception)
                self.assertEqual(1, len(reddit.calls))
                self.assertEqual(1, len(captured.records))
                message = captured.records[0].getMessage()
                self.assertIn("outcome=unexpected reason=unexpected_exception", message)
                self.assertIn("errorType=" + type(error).__name__, message)
                self.assertIn("elapsedSeconds=3.250", message)
                self.assertIn("quotaBefore={'used': 4, 'remaining': 996", message)
                self.assertIn("quotaAfter={'used': 5, 'remaining': 995", message)
                self.assertNotIn("exception-secret-sentinel", message)

    def testSensitiveDataExcludedEvenFromMalformedQuotaValues(self):
        reddit = FakeReddit(response={"json": {"errors": [[
            "UNKNOWN", "provider-message-sentinel", "provider-field-sentinel"
        ]]}})
        reddit.auth.limits.update(
            used="quota-secret-sentinel", password="password-sentinel",
            access_token="access-token-sentinel",
        )
        with self.assertLogs(transport.loggerName, level=logging.INFO) as captured:
            result = transport.attemptRedditPm(
                self.payload, client=transport.PrawRedditPmClient(reddit)
            )
        self.assertEqual(transport.transient, result.outcome)
        message = captured.records[0].getMessage()
        self.assertIn("quotaBefore={'used': None, 'remaining': 996", message)
        for sensitive in (
                self.payload.recipient, self.payload.subject, self.payload.body,
                "password-sentinel", "secret-sentinel", "access-token-sentinel",
                "quota-secret-sentinel"):
            self.assertNotIn(sensitive, message)
        self.assertEqual([{"code": "UNKNOWN", "message": "provider-message-sentinel",
                           "field": "provider-field-sentinel"}],
                         json.loads(message.split(" providerErrors=", 1)[1]))

    def testClassifiedExceptionsRetainOutcomeReasonAndRetryMetadata(self):
        cases = (
            (APIException("RATELIMIT", "Try again in 2 minutes", "field"),
             transport.RedditPmAttemptResult(transport.rateLimited, "reddit_ratelimit", None, 120)),
            (APIException("USER_DOESNT_EXIST", "provider-secret-sentinel", "field"),
             transport.RedditPmAttemptResult(transport.terminal, "user_doesnt_exist", "noexist", None)),
            (requests.ReadTimeout("provider-secret-sentinel"),
             transport.RedditPmAttemptResult(transport.indeterminate, "transport_failure", None, None)),
        )
        for error, expected in cases:
            with self.subTest(outcome=expected.outcome):
                reddit = FakeReddit(error=error)
                with self.assertLogs(transport.loggerName, level=logging.INFO) as captured, \
                        patch("time.monotonic", side_effect=[30.0, 31.5]):
                    result = transport.attemptRedditPm(
                        self.payload, client=transport.PrawRedditPmClient(reddit)
                    )
                self.assertEqual(expected._replace(noSend=expected.outcome in {transport.terminal, transport.rateLimited}), result)
                self.assertEqual(1, len(reddit.calls))
                self.assertEqual(1, len(captured.records))
                message = captured.records[0].getMessage()
                self.assertIn("outcome=%s reason=%s" % (expected.outcome, expected.reason), message)
                self.assertIn("elapsedSeconds=1.500", message)
                self.assertIn("quotaBefore={'used': 4, 'remaining': 996", message)
                self.assertIn("quotaAfter={'used': 5, 'remaining': 995", message)
                details = json.loads(message.split(" providerErrors=", 1)[1])
                if isinstance(error, APIException):
                    self.assertEqual([{"code": item.error_type, "message": item.message,
                                       "field": item.field} for item in error.items], details)
                else:
                    self.assertEqual([], details)
                    self.assertNotIn("provider-secret-sentinel", message)

    def testDiagnosticFailuresCannotMaskSendResultOrOriginalException(self):
        for failureTarget in ("time.monotonic", "logger.log"):
            for sendError in (None, RuntimeError("original-send-error")):
                with self.subTest(failureTarget=failureTarget, sendError=sendError):
                    reddit = FakeReddit(error=sendError)
                    failure = RuntimeError("diagnostic-secret-sentinel")
                    patcher = (patch("time.monotonic", side_effect=failure)
                               if failureTarget == "time.monotonic"
                               else patch.object(transport.logger, "log", side_effect=failure))
                    with patcher, patch.object(transport.logger, "handlers", [logging.NullHandler()]), \
                            patch.object(transport.logger, "propagate", False):
                        if sendError is None:
                            result = transport.attemptRedditPm(
                                self.payload, client=transport.PrawRedditPmClient(reddit)
                            )
                            self.assertEqual(transport.accepted, result.outcome)
                        else:
                            with self.assertRaises(RuntimeError) as raised:
                                transport.attemptRedditPm(
                                    self.payload, client=transport.PrawRedditPmClient(reddit)
                                )
                            self.assertIs(sendError, raised.exception)
                    self.assertEqual(1, len(reddit.calls))

    def testQuotaFailureAfterSendStillLogsBeforeSnapshotAndPreservesResult(self):
        class FailingAfterAuth:
            reads = 0

            @property
            def limits(self):
                self.reads += 1
                if self.reads == 2:
                    raise RuntimeError("quota-secret-sentinel")
                return {"used": 4, "remaining": 996, "reset_timestamp": 1700000600}

        for sendError in (None, APIException("RATELIMIT", "Try again in 2 minutes", "field")):
            with self.subTest(sendError=sendError):
                reddit = FakeReddit(error=sendError)
                reddit.auth = FailingAfterAuth()
                with self.assertLogs(transport.loggerName, level=logging.INFO) as captured:
                    result = transport.attemptRedditPm(
                        self.payload, client=transport.PrawRedditPmClient(reddit)
                    )
                self.assertEqual(transport.accepted if sendError is None else transport.rateLimited,
                                 result.outcome)
                self.assertEqual(2, reddit.auth.reads)
                self.assertEqual(1, len(reddit.calls))
                message = captured.records[0].getMessage()
                self.assertIn("quotaBefore={'used': 4, 'remaining': 996", message)
                self.assertIn("quotaAfter={'used': None, 'remaining': None, 'reset_timestamp': None}", message)
                self.assertNotIn("quota-secret-sentinel", message)


    def testPinnedPrawSnapshotsUseOverriddenIdentityWithoutExtraRequests(self):
        cases = (
            (200, b'{"json":{"errors":[]}}',
             transport.RedditPmAttemptResult(transport.accepted, "accepted", None, None)),
            (429, b'{}',
             transport.RedditPmAttemptResult(transport.rateLimited, "http_429", None, 23)),
            (200, b'{"json":{"errors":[["RATELIMIT","Try again in 2 minutes","field"]]}}',
             transport.RedditPmAttemptResult(transport.rateLimited, "reddit_ratelimit", None, 120)),
            (200, b'{"json":{"errors":[["USER_DOESNT_EXIST","provider-secret-sentinel","field"]]}}',
             transport.RedditPmAttemptResult(transport.terminal, "user_doesnt_exist", "noexist", None)),
            (200, b'{"json":{"errors":[["VALIDATION_ERRORS","The value cannot be accepted","text"],["OTHER","more detail","subject"]]}}',
             transport.RedditPmAttemptResult(transport.transient, "reddit_api_error", None, None)),
        )
        for status, body, expected in cases:
            with self.subTest(status=status, reason=expected.reason):
                session = RecordingSession(status, body)
                client = transport.createRedditPmClient(
                    username="override-bot", clientId="override-public-client",
                    password="override-password-sentinel", clientSecret="override-secret-sentinel",
                    userAgent="diagnostics-test", session=session,
                )
                with self.assertLogs(transport.loggerName, level=logging.INFO) as captured, \
                        patch("time.time", return_value=1700000000), \
                        patch("time.monotonic", side_effect=[40.0, 44.0]), \
                        patch("prawcore.sessions.time.sleep") as sleep:
                    result = transport.attemptRedditPm(self.payload, client=client)
                self.assertEqual(expected._replace(noSend=expected.outcome in {transport.terminal, transport.rateLimited}), result)
                self.assertEqual([
                    ("post", "https://www.reddit.com/api/v1/access_token"),
                    ("POST", "https://oauth.reddit.com/api/compose"),
                ], session.calls)
                sleep.assert_not_called()
                self.assertEqual(1, len(captured.records))
                message = captured.records[0].getMessage()
                self.assertIn("username=override-bot clientId=override-public-client", message)
                self.assertIn("elapsedSeconds=4.000", message)
                self.assertIn("quotaBefore={'used': None, 'remaining': None, 'reset_timestamp': None}", message)
                self.assertIn("quotaAfter={'used': 5, 'remaining': 995.0, 'reset_timestamp': 1700000600}", message)
                for sensitive in ("override-password-sentinel", "override-secret-sentinel",
                                  "access-token-sentinel",
                                  self.payload.recipient, self.payload.subject, self.payload.body,
                                  "default-bot", "default-public-client"):
                    self.assertNotIn(sensitive, message)
                providerErrors = json.loads(body).get("json", {}).get("errors", [])
                self.assertEqual([dict(zip(("code", "message", "field"), e)) for e in providerErrors],
                                 json.loads(message.split(" providerErrors=", 1)[1]))


if __name__ == "__main__":
    unittest.main()
