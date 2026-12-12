"""One logical, persistence-free Reddit private-message attempt."""

import json
import logging
import re
import time
from collections import namedtuple
from urllib.parse import urlsplit

import praw
import requests
from praw.exceptions import APIException, PRAWException
from prawcore import PrawcoreException, RequestException, ResponseException, ServerError, TooManyRequests
from prawcore import OAuthException, Requestor

from util import Const
from reddit_pm_vocabulary import (
    ATTEMPT_ACCEPTED as accepted,
    ATTEMPT_INDETERMINATE as indeterminate,
    ATTEMPT_PRE_COMPOSE_AUTH_REJECTED as preComposeAuthRejected,
    ATTEMPT_PAYLOAD_REJECTED as payloadRejected,
    ATTEMPT_RATE_LIMITED as rateLimited,
    ATTEMPT_TERMINAL as terminal,
    ATTEMPT_TRANSIENT as transient,
)


loggerName = __name__
logger = logging.getLogger(loggerName)

defaultTimeout = 16
OAUTH_REJECTION_CODES = frozenset({"invalid_grant", "invalid_client", "unauthorized_client"})
terminalErrors = {
    "USER_DOESNT_EXIST": ("user_doesnt_exist", "noexist"),
    "NOT_WHITELISTED_BY_USER_MESSAGE": ("not_whitelisted", "whitelist"),
    "NO_TEXT": ("no_text", "empty"),
    "INVALID_USER": ("invalid_user", "invalid_user"),
}


class RedditPmPayload(namedtuple("RedditPmPayloadFields", "recipient subject body")):
    __slots__ = ()


class RedditPmAttemptResult(namedtuple(
        "RedditPmAttemptResultFields",
        "outcome reason terminalStatus retryAfterSeconds noSend")):
    __slots__ = ()


RedditPmAttemptResult.__new__.__defaults__ = (None, None, False)


class _ComposeExpired(Exception):
    """This HTTP start was refused; earlier starts may still be uncertain."""

    def __init__(self, previousError, composeStarts):
        super().__init__("Compose HTTP start refused")
        self.previousError = previousError
        self.composeStarts = composeStarts


class _ComposeGate:
    def __init__(self, beforeCompose):
        self.beforeCompose = beforeCompose
        self.previousError = None
        self.composeStarts = 0
        self.previousNoSend = False
        self.uncertain = False


class _ComposeRequestor(Requestor):
    def __init__(self, *args, composeGate=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.composeGate = composeGate

    def request(self, method, url, **kwargs):
        gate = self.composeGate
        if (gate is None or method.upper() != "POST" or
                urlsplit(url).path.rstrip("/") != "/api/compose"):
            return super().request(method, url, **kwargs)
        options = {"mayHaveSent": gate.composeStarts > 0}
        if gate.composeStarts and gate.previousNoSend:
            options["previousNoSend"] = True
        if not gate.beforeCompose(**options):
            raise _ComposeExpired(gate.previousError, gate.composeStarts)
        gate.composeStarts += 1
        try:
            response = super().request(method, url, **kwargs)
        except RequestException as error:
            gate.previousError = error
            gate.previousNoSend = False
            gate.uncertain = True
            raise
        if response.status_code >= 500:
            gate.previousError = ServerError(response)
        gate.previousNoSend = response.status_code in {401, 429}
        if response.status_code == 200:
            try:
                result = _rawApiErrorResult(response.json())
                gate.previousNoSend = result is not None and result.outcome in {terminal, rateLimited, payloadRejected}
            except (ValueError, TypeError):
                gate.previousNoSend = False
        gate.uncertain = gate.uncertain or not gate.previousNoSend
        return response


class PrawRedditPmClient:
    def __init__(self, reddit, composeGate=None):
        self.reddit = reddit
        self.composeGate = composeGate

    def sendMessage(self, payload):
        if self.composeGate is not None:
            self.composeGate.previousError = None
            self.composeGate.composeStarts = 0
            self.composeGate.previousNoSend = False
            self.composeGate.uncertain = False
        return self.reddit.request(
            method="POST",
            path="/api/compose",
            data={
                "subject": payload.subject,
                "text": payload.body,
                "to": payload.recipient,
            },
        )


def createRedditPmClient(clientId=None, clientSecret=None, username=None,
                         password=None, userAgent=None, session=None,
                         timeout=defaultTimeout, beforeCompose=None):
    gate = _ComposeGate(beforeCompose) if beforeCompose is not None else None
    reddit = praw.Reddit(
        client_id=clientId if clientId is not None else Const.SUMMARYBOT_CLIENT_ID,
        client_secret=(clientSecret if clientSecret is not None
                       else Const.SUMMARYBOT_CLIENT_SECRET),
        username=username if username is not None else Const.SUMMARY_BOT_USERNAME,
        password=password if password is not None else Const.SUMMARY_BOT_PASSWORD,
        user_agent=userAgent if userAgent is not None else Const.SUMMARYBOT_USER_AGENT,
        ratelimit_seconds=0,
        timeout=timeout,
        check_for_updates=False,
        requestor_class=_ComposeRequestor,
        requestor_kwargs={"session": session, "timeout": timeout,
                          "composeGate": gate},
    )
    return PrawRedditPmClient(reddit, composeGate=gate)


def createRedditPmClientForSender(senderKey, beforeCompose=None, session=None,
                                  timeout=defaultTimeout):
    from reddit_pm_senders import REDDIT_PM_SENDERS, getRedditPmSenderCredentials
    if senderKey not in REDDIT_PM_SENDERS:
        raise ValueError("Unsupported Reddit PM sender")
    credentials = getRedditPmSenderCredentials(senderKey)
    fields = {"clientId", "clientSecret", "username", "password", "userAgent"}
    if (set(credentials) != fields or any(
            not isinstance(value, str) or not value.strip() for value in credentials.values())
            or credentials["username"] != senderKey):
        raise ValueError("Invalid explicit Reddit PM sender credentials")
    return createRedditPmClient(beforeCompose=beforeCompose, session=session,
                                timeout=timeout, **credentials)


def _parseRetryAfter(message):
    if not message:
        return None
    match = re.search(
        r"(?:for|in)\s+(\d+(?:\.\d+)?)\s*(milliseconds?|seconds?|minutes?|hours?)",
        str(message),
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    amount = float(match.group(1))
    unit = match.group(2).lower()
    if unit.startswith("millisecond"):
        return amount / 1000
    if unit.startswith("minute"):
        return amount * 60
    if unit.startswith("hour"):
        return amount * 60 * 60
    return amount


def _headerRetryAfter(headers):
    value = headers.get("Retry-After") or headers.get("retry-after")
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _apiErrorResult(errorType, message=None, field=None):
    normalizedType = errorType if isinstance(errorType, str) else None
    if (normalizedType == "VALIDATION_ERRORS" and field == "text" and
            message == "The value cannot be accepted"):
        return RedditPmAttemptResult(payloadRejected, "text_validation")
    if normalizedType == "RATELIMIT":
        return RedditPmAttemptResult(
            rateLimited,
            "reddit_ratelimit",
            retryAfterSeconds=_parseRetryAfter(message),
        )
    if normalizedType in terminalErrors:
        reason, terminalStatus = terminalErrors[normalizedType]
        return RedditPmAttemptResult(
            terminal, reason, terminalStatus=terminalStatus
        )
    return RedditPmAttemptResult(transient, "reddit_api_error")


def _rawApiErrorResult(response):
    if not isinstance(response, dict):
        return None
    jsonBody = response.get("json")
    if not isinstance(jsonBody, dict):
        return None
    errors = jsonBody.get("errors")
    if not isinstance(errors, list) or not errors:
        return None
    items = []
    for item in errors:
        if (isinstance(item, (list, tuple)) and len(item) == 3 and
                all(isinstance(value, str) for value in item)):
            items.append((item[0], item[1], item[2]))
        elif (isinstance(item, dict) and
              isinstance(item.get("error_type") or item.get("reason"), str) and
              isinstance(item.get("message", item.get("explanation")), str) and
              isinstance(item.get("field"), str)):
            items.append((item.get("error_type") or item.get("reason"),
                          item.get("message", item.get("explanation")), item["field"]))
        else:
            return RedditPmAttemptResult(transient, "reddit_api_error")
    return _apiErrorsResult(items)


def _apiErrorsResult(items):
    results = [_apiErrorResult(code, message, field) for code, message, field in items]
    if not results or any(result.outcome not in {terminal, rateLimited, payloadRejected} for result in results):
        return RedditPmAttemptResult(transient, "reddit_api_error")
    if any((result.outcome, result.reason) != (results[0].outcome, results[0].reason)
           for result in results):
        return RedditPmAttemptResult(transient, "reddit_api_error")
    if results[0].outcome == rateLimited:
        delays = [result.retryAfterSeconds for result in results if result.retryAfterSeconds is not None]
        return results[0]._replace(retryAfterSeconds=max(delays) if delays else None)
    return results[0]


def _isAcceptedComposeResponse(response):
    return response == {"json": {"errors": []}}


def _exceptionResult(error):
    if isinstance(error, TooManyRequests):
        return RedditPmAttemptResult(
            rateLimited,
            "http_429",
            retryAfterSeconds=_headerRetryAfter(error.response.headers),
        )
    if isinstance(error, ServerError):
        return RedditPmAttemptResult(transient, "server_error")
    if isinstance(error, APIException):
        return _apiErrorsResult([(item.error_type, item.message, item.field) for item in error.items])
    if isinstance(error, RequestException):
        if isinstance(error.original_exception, requests.RequestException):
            return RedditPmAttemptResult(indeterminate, "transport_failure")
        return None
    if isinstance(error, requests.RequestException):
        return RedditPmAttemptResult(indeterminate, "transport_failure")
    if isinstance(error, ResponseException):
        return RedditPmAttemptResult(transient, "reddit_http_error")
    if isinstance(error, (PrawcoreException, PRAWException)):
        return RedditPmAttemptResult(transient, "reddit_client_error")
    return None


def _quotaSnapshot(client):
    snapshot = dict.fromkeys(("used", "remaining", "reset_timestamp"))
    try:
        limits = client.reddit.auth.limits or {}
        for key in snapshot:
            value = limits.get(key)
            if type(value) in (int, float):
                snapshot[key] = value
    except Exception:
        pass
    return snapshot


def _providerErrorDetails(source):
    """Keep every provider error for diagnostics, separate from classification."""
    if isinstance(source, APIException):
        return [{"code": item.error_type, "message": item.message, "field": item.field}
                for item in source.items]
    if not isinstance(source, dict) or not isinstance(source.get("json"), dict):
        return []
    errors = source["json"].get("errors")
    if not isinstance(errors, list):
        return []
    details = []
    for item in errors:
        if isinstance(item, (list, tuple)):
            code = item[0] if item else None
            message = item[1] if len(item) > 1 else None
            field = item[2] if len(item) > 2 else None
        elif isinstance(item, dict):
            code = item.get("error_type") or item.get("reason")
            message = item.get("message") or item.get("explanation")
            field = item.get("field")
        else:
            code, message, field = item, None, None
        details.append({"code": code, "message": message, "field": field})
    return details


def _logAttemptDiagnostics(client, quotaBefore, startedAt, result, errorType,
                           providerErrorSource=None):
    elapsedSeconds = ("%.3f" % (time.monotonic() - startedAt)
                      if startedAt is not None else None)
    quotaAfter = _quotaSnapshot(client)
    config = getattr(getattr(client, "reddit", None), "config", None)
    oauthDetail = ""
    if isinstance(providerErrorSource, OAuthException):
        code = providerErrorSource.error
        code = code if isinstance(code, str) and code in OAUTH_REJECTION_CODES else "unrecognized"
        oauthDetail = " oauthCode=" + code
    logger.log(
        logging.ERROR if errorType else logging.INFO,
        "Reddit PM attempt outcome=%s reason=%s username=%s clientId=%s "
        "elapsedSeconds=%s quotaBefore=%s quotaAfter=%s%s%s providerErrors=%s",
        result.outcome if result is not None else "unexpected",
        result.reason if result is not None else "unexpected_exception",
        getattr(config, "username", None),
        getattr(config, "client_id", None),
        elapsedSeconds, quotaBefore, quotaAfter,
        " errorType=" + errorType if errorType else "",
        oauthDetail,
        json.dumps(_providerErrorDetails(providerErrorSource), ensure_ascii=True),
    )


def attemptRedditPm(payload, client=None):
    if not isinstance(payload, RedditPmPayload):
        raise TypeError("payload must be RedditPmPayload")
    if client is None:
        client = createRedditPmClient()

    quotaBefore = _quotaSnapshot(client)
    try:
        startedAt = time.monotonic()
    except Exception:
        startedAt = None
    result = None
    errorType = None
    providerErrorSource = None
    try:
        response = client.sendMessage(payload)
        providerErrorSource = response
        result = _rawApiErrorResult(response)
        if result is None:
            if _isAcceptedComposeResponse(response):
                result = RedditPmAttemptResult(accepted, "accepted")
            else:
                result = RedditPmAttemptResult(transient, "reddit_client_error")
    except _ComposeExpired as error:
        if error.previousError is not None:
            providerErrorSource = error.previousError
            result = _exceptionResult(error.previousError)
            if result is None:
                raise error.previousError
        elif error.composeStarts:
            result = RedditPmAttemptResult(indeterminate, "indeterminate")
        else:
            result = RedditPmAttemptResult("expired", "send_deadline")
    except (PRAWException, PrawcoreException, requests.RequestException) as error:
        providerErrorSource = error
        result = _exceptionResult(error)
        if isinstance(error, OAuthException):
            errorType = type(error).__name__
            code = error.error if error.error in OAUTH_REJECTION_CODES else "unrecognized"
            gate = getattr(client, "composeGate", None)
            if code in OAUTH_REJECTION_CODES and gate is not None and gate.composeStarts == 0:
                result = RedditPmAttemptResult(preComposeAuthRejected, "reddit_client_error")
            elif gate is not None and gate.previousError is not None:
                result = _exceptionResult(gate.previousError)
        if result is None:
            errorType = type(error).__name__
            raise
    except Exception as error:
        errorType = type(error).__name__
        raise
    finally:
        gate = getattr(client, "composeGate", None)
        if result is not None and result.outcome == payloadRejected and gate is not None and gate.uncertain:
            result = (_exceptionResult(gate.previousError) if gate.previousError is not None
                      else RedditPmAttemptResult(indeterminate, "indeterminate"))
        try:
            _logAttemptDiagnostics(client, quotaBefore, startedAt, result, errorType,
                                   providerErrorSource)
        except Exception:
            pass
    gate = getattr(client, "composeGate", None)
    noSend = result.outcome in {terminal, rateLimited, payloadRejected}
    if gate is not None:
        noSend = noSend and gate.composeStarts > 0 and not gate.uncertain
    return result._replace(noSend=noSend)
