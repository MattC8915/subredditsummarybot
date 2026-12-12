"""Allowlisted, payload-free observability for the Reddit PM queue."""

import datetime

import reddit_pm_vocabulary as vocabulary


STAT_CATEGORY = "sub_requests"

EVENT_IDENTIFIERS = frozenset({
    "enqueue-created",
    "enqueue-already-active",
    "enqueue-already-expired",
    "producer-handoff-failure",
    "producer-long-waiting",
    "producer-empty",
    "producer-already-finalized",
    "producer-invalid-user",
    "recipient-cooldown",
    "producer-sweep-skipped",
    "accepted",
    "terminal",
    "expired",
    "http-429-deferred",
    "reddit-ratelimit-deferred",
    "sender-unavailable",
    "retryable",
    "indeterminate",
    "takeover",
    "quarantined",
    "stale-finalization",
    "no-work",
    "dispatcher-error",
    "validation-failure",
    "operator-requeue-success",
    "operator-requeue-refused",
    "operator-requeue-error",
})

HEAD_CONDITIONS = (
    "none", "pending", "claimed", "deferred", "recoverable",
    "finalizing", "finalize_recoverable",
)
GAUGE_IDENTIFIERS = frozenset({
    "queue-active-count",
    "queue-quarantined-count",
    "queue-expired-count",
    "queue-oldest-active-age-seconds",
    *("queue-head-" + condition for condition in HEAD_CONDITIONS),
})
MEASUREMENT_IDENTIFIERS = frozenset({"queue-drain-duration-seconds"})
ALLOWED_IDENTIFIERS = EVENT_IDENTIFIERS | GAUGE_IDENTIFIERS | MEASUREMENT_IDENTIFIERS
METRIC_FIELDS = frozenset({"date", "stat_category", "value", "identifier"})


def utcNow():
    return datetime.datetime.now(datetime.timezone.utc)


class QueueMetrics:
    """Use UTC by default; preserve explicit clocks/dates without reinterpretation.

    Production callers supplying a clock or result date must provide an aware
    datetime. Naive injected dates remain unchanged for legacy callers/tests.
    """

    def __init__(self, recorder, clock=None):
        if not callable(recorder):
            raise TypeError("Queue metrics recorder must be callable")
        self.recorder = recorder
        self.clock = clock or utcNow

    def recordEvent(self, identifier, value=1):
        if identifier not in EVENT_IDENTIFIERS:
            raise ValueError("Unsupported Reddit PM queue event identifier")
        self.recordRecords([self._record(identifier, value)])

    def recordEventCounts(self, counts):
        records = []
        for identifier, value in counts.items():
            if identifier not in EVENT_IDENTIFIERS:
                raise ValueError("Unsupported Reddit PM queue event identifier")
            if value:
                records.append(self._record(identifier, value))
        if records:
            self.recordRecords(records)

    def recordSnapshot(self, status):
        self.recordRecords(self._snapshotRecords(status))

    def recordDispatch(self, result, status):
        self.recordDispatchBatch([result], status)

    def recordDispatchBatch(self, results, status, resultDates=None):
        records = self._dispatchRecords(results, resultDates=resultDates)
        records.extend(self._snapshotRecords(status))
        self.recordRecords(records)

    def recordDispatchEvents(self, results, resultDates=None):
        self.recordRecords(self._dispatchRecords(results, resultDates=resultDates))

    def _dispatchRecords(self, results, resultDates=None):
        records = []
        results = list(results)
        if resultDates is not None:
            resultDates = list(resultDates)
            if len(resultDates) != len(results):
                raise ValueError("Dispatch result dates must match result count")
        for index, result in enumerate(results):
            resultDate = None if resultDates is None else resultDates[index]
            records.extend(
                self._record(identifier, 1, date=resultDate)
                for identifier in eventsForDispatchResult(result)
            )
            if result.drainDurationSeconds is not None:
                if result.kind not in {"accepted", "terminal", "recipient_cooldown"} or not result.committed:
                    raise ValueError("Drain duration requires confirmed finalization")
                records.append(self._record(
                    "queue-drain-duration-seconds", result.drainDurationSeconds,
                    date=resultDate,
                ))
        return records

    def recordRecords(self, records):
        checked = []
        for record in records:
            if not isinstance(record, dict) or frozenset(record) != METRIC_FIELDS:
                raise ValueError("Reddit PM queue metrics contain unsupported fields")
            if record["stat_category"] != STAT_CATEGORY:
                raise ValueError("Reddit PM queue metrics use an unsupported category")
            identifier = record["identifier"]
            if identifier not in ALLOWED_IDENTIFIERS:
                raise ValueError("Unsupported Reddit PM queue metric identifier")
            self._validateValue(record["value"])
            if not isinstance(record["date"], datetime.datetime):
                raise ValueError("Reddit PM queue metric date must be a datetime")
            checked.append(dict(record))
        self.recorder(checked)

    def _record(self, identifier, value, date=None):
        self._validateValue(value)
        return {
            "date": self.clock() if date is None else date,
            "stat_category": STAT_CATEGORY,
            "value": value,
            "identifier": identifier,
        }

    def _snapshotRecords(self, status):
        if not isinstance(status, dict):
            raise ValueError("Reddit PM queue status must be a mapping")
        activeCount = self._nonnegativeInteger(status.get("activeCount", 0))
        quarantinedCount = self._nonnegativeInteger(status.get("quarantinedCount", 0))
        oldestAge = self._nonnegativeInteger(status.get("oldestActiveAgeSeconds", 0))
        head = status.get("head")
        condition = "none" if head is None else head.get("condition")
        if condition not in HEAD_CONDITIONS:
            raise ValueError("Unsupported Reddit PM queue head condition")
        records = [
            self._record("queue-active-count", activeCount),
            self._record("queue-quarantined-count", quarantinedCount),
            self._record("queue-expired-count", self._nonnegativeInteger(status.get("expiredCount", 0))),
            self._record("queue-oldest-active-age-seconds", oldestAge),
        ]
        records.extend(
            self._record("queue-head-" + candidate, int(candidate == condition))
            for candidate in HEAD_CONDITIONS
        )
        return records

    @staticmethod
    def _validateValue(value):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("Reddit PM queue metric values must be nonnegative integers")

    @classmethod
    def _nonnegativeInteger(cls, value):
        cls._validateValue(value)
        return value


def eventForDispatchResult(result):
    kind = result.kind
    detail = result.detail
    if kind == vocabulary.DISPATCH_EXPIRED:
        return "expired"
    if kind == vocabulary.DISPATCH_ACCEPTED:
        return "accepted"
    if kind == vocabulary.DISPATCH_RECIPIENT_COOLDOWN:
        return "recipient-cooldown"
    if kind == vocabulary.DISPATCH_TERMINAL:
        return "terminal"
    if kind == vocabulary.DISPATCH_DEFERRED:
        if detail == "http_429":
            return "http-429-deferred"
        if detail == "reddit_ratelimit":
            return "reddit-ratelimit-deferred"
        if detail == "sender_unavailable":
            return "sender-unavailable"
        raise ValueError("Deferred Reddit PM result lacks an allowlisted structured reason")
    if kind in {vocabulary.DISPATCH_RETRY_SCHEDULED,
                vocabulary.DISPATCH_QUARANTINED} and detail == "indeterminate":
        return "indeterminate"
    if kind in {vocabulary.DISPATCH_TAKEOVER,
                vocabulary.DISPATCH_QUARANTINED} and detail == "takeover":
        return "takeover"
    if kind == vocabulary.DISPATCH_RETRY_SCHEDULED:
        return "retryable"
    if kind == vocabulary.DISPATCH_QUARANTINED:
        return "quarantined"
    if kind == vocabulary.DISPATCH_STALE:
        return "stale-finalization"
    if kind == vocabulary.DISPATCH_NO_WORK:
        return "no-work"
    if kind == vocabulary.DISPATCH_VALIDATION_FAILURE:
        return "validation-failure"
    if kind == vocabulary.DISPATCH_ERROR:
        return "dispatcher-error"
    raise ValueError("Unsupported Reddit PM dispatch outcome")


def eventsForDispatchResult(result):
    if result.kind != vocabulary.DISPATCH_QUARANTINED:
        return (eventForDispatchResult(result),)
    if result.detail == "text_validation":
        return ("quarantined",)
    if result.detail == "indeterminate":
        causeEvent = "indeterminate"
    elif result.detail == "takeover":
        causeEvent = "takeover"
    elif result.detail in {"transient", vocabulary.ATTEMPT_PRE_COMPOSE_AUTH_REJECTED}:
        causeEvent = "retryable"
    else:
        causeEvent = "dispatcher-error"
    return causeEvent, "quarantined"


def eventForProducerResult(result):
    kind = result.get("kind")
    if kind == "invalid_user":
        return "producer-invalid-user"
    if kind == "recipient_cooldown":
        return "recipient-cooldown"
    if kind == "enqueued":
        if result.get("state") == "expired":
            return "enqueue-already-expired"
        return "enqueue-already-active" if result.get("existing") else "enqueue-created"
    if kind == "already_finalized":
        return "producer-already-finalized"
    if kind == "long_waiting":
        return "producer-long-waiting"
    if kind == "empty":
        return "producer-empty"
    raise ValueError("Unsupported Reddit PM producer outcome")


def eventForRequeueResult(result):
    if result.kind == "accepted":
        return "operator-requeue-success"
    if result.kind == "validation_failure":
        return "operator-requeue-refused"
    if result.kind == "error":
        return "operator-requeue-error"
    raise ValueError("Unsupported Reddit PM requeue outcome")


def recordToIntStats(records, connectionFactory=None):
    if connectionFactory is None:
        from db.reddit_pm_delivery_db_helper import createPostgresConnection
        connectionFactory = createPostgresConnection
    connection = connectionFactory()
    cursor = None
    try:
        cursor = connection.cursor()
        cursor.execute("SET LOCAL statement_timeout = %s", (1000,))
        cursor.execute("SET LOCAL lock_timeout = %s", (250,))
        cursor.executemany(
            "INSERT INTO public.int_stats (date, stat_category, value, identifier) "
            "VALUES (%s, %s::stat_category, %s, %s)",
            [(record["date"], record["stat_category"], record["value"],
              record["identifier"]) for record in records],
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        try:
            if cursor is not None:
                cursor.close()
        finally:
            connection.close()


def createQueueMetrics(recorder=None, clock=None):
    return QueueMetrics(recorder or recordToIntStats, clock=clock)
