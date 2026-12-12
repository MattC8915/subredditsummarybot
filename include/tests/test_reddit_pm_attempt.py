import hashlib
import json
import logging
import unittest
from pathlib import Path
from unittest.mock import patch

import requests
from praw.exceptions import APIException
from prawcore import RequestException

from reddit import reddit_pm_transport as transport


class FakeClient:
    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.calls = []

    def sendMessage(self, payload):
        self.calls.append(payload)
        if self.error:
            raise self.error
        return self.result


class RecordingSession:
    def __init__(self, composeStatus=200, composeBody=None, composeHeaders=None,
                 composeError=None):
        self.headers = {}
        self.calls = []
        self.composeStatus = composeStatus
        self.composeBody = composeBody or b'{"json":{"errors":[]}}'
        self.composeHeaders = composeHeaders or {}
        self.composeError = composeError

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        response = requests.Response()
        response.url = url
        if url.endswith("/api/v1/access_token"):
            response.status_code = 200
            response._content = (
                b'{"access_token":"token","token_type":"bearer",'
                b'"expires_in":3600,"scope":"privatemessages"}'
            )
        else:
            if self.composeError:
                raise self.composeError
            if isinstance(self.composeStatus, list):
                response.status_code = self.composeStatus.pop(0)
            else:
                response.status_code = self.composeStatus
            response._content = self.composeBody
        response.headers = {"content-type": "application/json", **self.composeHeaders}
        return response


class RedditPmAttemptTest(unittest.TestCase):
    def setUp(self):
        self.payload = transport.RedditPmPayload("recipient", "private subject", "private body")

    def testPayloadAndResultAreImmutable(self):
        result = transport.RedditPmAttemptResult(transport.accepted, "accepted")
        with self.assertRaises(AttributeError):
            self.payload.subject = "changed"
        with self.assertRaises(AttributeError):
            result.outcome = transport.transient

    def testAcceptedMakesOneLogicalAttempt(self):
        client = FakeClient(result={"json": {"errors": []}})

        result = transport.attemptRedditPm(self.payload, client=client)

        self.assertEqual(transport.accepted, result.outcome)
        self.assertEqual("accepted", result.reason)
        self.assertEqual([self.payload], client.calls)

    def testMalformedHttp200ComposeResultsAreNotAccepted(self):
        malformedResults = (
            None,
            {},
            {"unrelated": {}},
            {"json": {}},
            {"json": {"errors": None}},
            {"json": {"errors": ()}},
            {"json": {"errors": "unexpected"}},
            {"json": {"errors": {"unexpected": "shape"}}},
            {"json": {"errors": (["RATELIMIT", "later", "field"],)}},
            {"json": {"errors": []}, "unrelated": {}},
            {"json": {"errors": [], "unrelated": {}}},
            {"json": {"errors": [], "data": {}}},
            {"json": {"errors": [], "data": None}},
            {"json": {"errors": [], "data": []}},
            {"json": {"errors": [], "data": "unexpected"}},
            [],
            "accepted",
            1,
        )
        for response in malformedResults:
            with self.subTest(response=response):
                result = transport.attemptRedditPm(
                    self.payload, client=FakeClient(result=response)
                )
                self.assertEqual(transport.transient, result.outcome)
                self.assertEqual("reddit_client_error", result.reason)

    def testPinnedPrawComposeSuccessEnvelopeIsCharacterized(self):
        fixturePath = Path(__file__).with_name("fixtures") / \
            "praw_v7_8_1_compose_success.json"
        fixture = json.loads(fixturePath.read_text())
        source = fixture["source"]
        interaction = fixture["interaction"]
        responseBody = interaction["response"]["body"]
        encodedBody = json.dumps(responseBody).encode()

        self.assertEqual("praw-dev/praw", source["repository"])
        self.assertEqual("v7.8.1", source["tag"])
        self.assertEqual(
            "9e74044827006b9e6a54a29d88ca0e90df4925e2",
            source["commit"],
        )
        self.assertEqual(
            "tests/integration/cassettes/TestSubreddit.test_message.json",
            source["path"],
        )
        self.assertEqual("POST", interaction["request"]["method"])
        self.assertEqual("/api/compose/", interaction["request"]["path"])
        self.assertEqual(200, interaction["response"]["status"])
        self.assertEqual(
            interaction["response"]["body_sha256"],
            hashlib.sha256(encodedBody).hexdigest(),
        )

        session = RecordingSession(composeBody=encodedBody)
        client = transport.createRedditPmClient(
            clientId="client",
            clientSecret="secret",
            username="bot",
            password="password",
            userAgent="summarybot transport test",
            session=session,
        )

        response = client.sendMessage(self.payload)

        self.assertEqual(responseBody, response)

    def testJsonRateLimitReturnsDelayWithoutApplicationRetry(self):
        client = FakeClient(error=APIException("RATELIMIT", "Take a break for 12 seconds", "field"))
        result = transport.attemptRedditPm(self.payload, client=client)

        self.assertEqual(transport.rateLimited, result.outcome)
        self.assertEqual("reddit_ratelimit", result.reason)
        self.assertEqual(12, result.retryAfterSeconds)
        self.assertEqual(1, len(client.calls))

    def testRawJsonRateLimitIsSurfacedByPrawWithoutRetry(self):
        session = RecordingSession(composeBody=(
            b'{"json":{"errors":[["RATELIMIT",'
            b'"Try again in 2 minutes","field"]]}}'
        ))
        client = transport.createRedditPmClient(
            clientId="client",
            clientSecret="secret",
            username="bot",
            password="password",
            userAgent="summarybot transport test",
            session=session,
        )

        with patch("prawcore.sessions.time.sleep") as sleep:
            result = transport.attemptRedditPm(self.payload, client=client)

        composeCalls = [call for call in session.calls if call[1].endswith("/api/compose")]
        self.assertEqual(transport.rateLimited, result.outcome)
        self.assertEqual(120, result.retryAfterSeconds)
        self.assertEqual(1, len(composeCalls))
        sleep.assert_not_called()

    def testHttp429ReturnsStructuredDelayWithoutPrawRetry(self):
        session = RecordingSession(
            composeStatus=429,
            composeHeaders={"Retry-After": "23"},
        )
        client = transport.createRedditPmClient(
            clientId="client",
            clientSecret="secret",
            username="bot",
            password="password",
            userAgent="summarybot transport test",
            session=session,
        )

        with patch("prawcore.sessions.time.sleep") as sleep:
            result = transport.attemptRedditPm(self.payload, client=client)

        composeCalls = [call for call in session.calls if call[1].endswith("/api/compose")]
        self.assertEqual(transport.rateLimited, result.outcome)
        self.assertEqual("http_429", result.reason)
        self.assertEqual(23, result.retryAfterSeconds)
        self.assertEqual(1, len(composeCalls))
        sleep.assert_not_called()

    def testTerminalJsonErrorsMapToExistingStatuses(self):
        cases = [
            ("USER_DOESNT_EXIST", "user_doesnt_exist", "noexist"),
            ("NOT_WHITELISTED_BY_USER_MESSAGE", "not_whitelisted", "whitelist"),
            ("NO_TEXT", "no_text", "empty"),
            ("INVALID_USER", "invalid_user", "invalid_user"),
        ]
        for errorType, reason, terminalStatus in cases:
            with self.subTest(errorType=errorType):
                client = FakeClient(error=APIException(errorType, "sensitive provider message", "field"))
                result = transport.attemptRedditPm(self.payload, client=client)
                self.assertEqual(transport.terminal, result.outcome)
                self.assertEqual(reason, result.reason)
                self.assertEqual(terminalStatus, result.terminalStatus)
                self.assertEqual(1, len(client.calls))

    def testExhaustedServerFailureIsTransient(self):
        session = RecordingSession(composeStatus=503)
        client = transport.createRedditPmClient(
            clientId="client",
            clientSecret="secret",
            username="bot",
            password="password",
            userAgent="summarybot transport test",
            session=session,
            timeout=7,
        )

        with patch("prawcore.sessions.time.sleep") as sleep:
            result = transport.attemptRedditPm(self.payload, client=client)

        composeCalls = [call for call in session.calls if call[1].endswith("/api/compose")]
        self.assertEqual(transport.transient, result.outcome)
        self.assertEqual("server_error", result.reason)
        self.assertEqual(3, len(composeCalls))
        self.assertEqual(2, sleep.call_count)
        self.assertTrue(all(call[2]["timeout"] == 16.0 for call in composeCalls))

    def testExhaustedTransportFailuresAreIndeterminate(self):
        cases = [
            requests.ConnectTimeout("connect"),
            requests.ReadTimeout("read"),
            requests.ConnectionError("connection"),
        ]
        for error in cases:
            with self.subTest(errorType=type(error).__name__):
                session = RecordingSession(composeError=error)
                client = transport.createRedditPmClient(
                    clientId="client",
                    clientSecret="secret",
                    username="bot",
                    password="password",
                    userAgent="summarybot transport test",
                    session=session,
                    timeout=7,
                )

                with patch("prawcore.sessions.time.sleep") as sleep:
                    result = transport.attemptRedditPm(self.payload, client=client)

                composeCalls = [
                    call for call in session.calls if call[1].endswith("/api/compose")
                ]
                self.assertEqual(transport.indeterminate, result.outcome)
                self.assertEqual("transport_failure", result.reason)
                self.assertEqual(3, len(composeCalls))
                self.assertEqual(2, sleep.call_count)
                self.assertTrue(all(call[2]["timeout"] == 16.0
                                    for call in composeCalls))

    def testDirectExpectedRequestsFailureIsIndeterminate(self):
        result = transport.attemptRedditPm(
            self.payload,
            client=FakeClient(error=requests.ReadTimeout("private endpoint")),
        )

        self.assertEqual(transport.indeterminate, result.outcome)
        self.assertEqual("transport_failure", result.reason)

    def testUnknownApiErrorKeepsGenericReasonButLogsExactProviderDetails(self):
        providerMessage = "recipient private subject private body"
        client = FakeClient(error=APIException(
            "SOMETHING_NEW", providerMessage, "field"
        ))

        with self.assertLogs(transport.loggerName, level=logging.INFO) as captured:
            result = transport.attemptRedditPm(self.payload, client=client)

        self.assertEqual(transport.transient, result.outcome)
        self.assertEqual("reddit_api_error", result.reason)
        self.assertEqual([{"code": "SOMETHING_NEW", "message": providerMessage, "field": "field"}],
                         json.loads(captured.records[0].getMessage().split(" providerErrors=", 1)[1]))

    def testPinnedPrawUsesConfiguredTokenTimeoutAndPrawcoreComposeTimeout(self):
        session = RecordingSession()
        client = transport.createRedditPmClient(
            clientId="client",
            clientSecret="secret",
            username="bot",
            password="password",
            userAgent="summarybot transport test",
            session=session,
            timeout=7,
        )

        result = transport.attemptRedditPm(self.payload, client=client)

        self.assertEqual(transport.accepted, result.outcome)
        self.assertEqual(2, len(session.calls))
        self.assertEqual(7, session.calls[0][2]["timeout"])
        self.assertEqual(16.0, session.calls[1][2]["timeout"])
        self.assertEqual(7, client.reddit.config.timeout)

    def testPinnedPrawRefreshesTokenAndRetriesWithinOneLogicalAttempt(self):
        session = RecordingSession(composeStatus=[401, 200])
        client = transport.createRedditPmClient(
            clientId="client",
            clientSecret="secret",
            username="bot",
            password="password",
            userAgent="summarybot transport test",
            session=session,
            timeout=7,
        )

        with patch("prawcore.sessions.time.sleep") as sleep:
            result = transport.attemptRedditPm(self.payload, client=client)

        tokenCalls = [
            call for call in session.calls
            if call[1].endswith("/api/v1/access_token")
        ]
        composeCalls = [call for call in session.calls if call[1].endswith("/api/compose")]
        self.assertEqual(transport.accepted, result.outcome)
        self.assertEqual(2, len(tokenCalls))
        self.assertEqual(2, len(composeCalls))
        self.assertEqual(1, sleep.call_count)
        self.assertTrue(all(call[2]["timeout"] == 7 for call in tokenCalls))
        self.assertTrue(all(call[2]["timeout"] == 16.0 for call in composeCalls))

    def testRequestExceptionWithUnexpectedCauseIsReraisedWithoutPayloadLogging(self):
        error = RequestException(
            RuntimeError("recipient private subject private body"), (), {}
        )

        with self.assertLogs(transport.loggerName, level=logging.ERROR) as captured, \
                self.assertRaises(RequestException):
            transport.attemptRedditPm(self.payload, client=FakeClient(error=error))

        logOutput = "\n".join(captured.output)
        self.assertIn("RequestException", logOutput)
        self.assertNotIn(self.payload.recipient, logOutput)
        self.assertNotIn(self.payload.subject, logOutput)
        self.assertNotIn(self.payload.body, logOutput)

    def testProgrammingExceptionIsReraisedWithoutPayloadLogging(self):
        with self.assertLogs(transport.loggerName, level=logging.ERROR) as captured, \
                self.assertRaises(RuntimeError):
            transport.attemptRedditPm(
                self.payload,
                client=FakeClient(error=RuntimeError(
                    "recipient private subject private body"
                )),
            )

        logOutput = "\n".join(captured.output)
        self.assertIn("RuntimeError", logOutput)
        self.assertNotIn(self.payload.recipient, logOutput)
        self.assertNotIn(self.payload.subject, logOutput)
        self.assertNotIn(self.payload.body, logOutput)


if __name__ == "__main__":
    unittest.main()
