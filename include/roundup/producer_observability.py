"""Best-effort, Reddit-only diagnostics. No persistence or delivery decisions."""
import contextlib
import contextvars
import datetime
import json
import re
import uuid
from collections import Counter
from functools import wraps


TERMINALS = (
    "matcher_load_failure", "shared_abort_unprocessed", "generation_failure",
    "recipient_cooldown", "already_finalized", "invalid_user", "recipient_validation_failure",
    "empty", "long_roundup", "already_active", "newly_queued", "handoff_failure", "expired",
)


def bestEffort(method):
    @wraps(method)
    def guarded(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except Exception:
            self.integrityFailure = True
    return guarded


def timestamp():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def exceptionFields(error, excluded=()):
    try:
        message = str(error)
        for value in excluded:
            if isinstance(value, str) and value:
                message = message.replace(value, "[omitted]")
        message = re.sub(r"(?im)^DETAIL:\s*Failing row contains.*$", "DETAIL: Failing row omitted", message)
        message = re.sub(r"(?i)(authorization\s*[=:]\s*Bearer\s+)\S+", r"\1[omitted]", message)
        message = re.sub(r"(?i)(password|passwd|token|secret|authorization)(\s*[=:]\s*)([^\s,;]+)",
                         r"\1\2[omitted]", message)
        message = re.sub(r"(://[^\s/:]+:)[^\s/@]+@", r"\1[omitted]@", message)
        message = " ".join(message.splitlines())
    except Exception:
        message = "Exception message unavailable"
    return {"exception_type": type(error).__name__, "exception_message": message[:2000],
            "exception_message_truncated": len(message) > 2000}


class ProducerReport:
    def __init__(self, cadence, deliveryDate, logger=None):
        self.cadence = getattr(cadence, "value", cadence)
        self.deliveryDate = deliveryDate
        self.invocationId = uuid.uuid4().hex
        self.startedAt = timestamp()
        self.logger = logger
        self.candidates = None
        self.terminals = {}
        self.loaded = 0
        self.preflighted = 0
        self.failureCount = 0
        self.partial = False
        self.aborted = False
        self.integrityFailure = False
        self.stage = "selection"
        self.sweep = {"status": "not_run", **dict.fromkeys(("created", "existing", "skipped", "failed", "recipient_cooldown"))}
        self.finalized = False

    @bestEffort
    def emit(self, stage, outcome, configId=None, error=None, excluded=(), **fields):
        if self.logger is None:
            from util.logging import log
            logger = log.logMessage
        else:
            logger = self.logger
        event = dict(timestamp=timestamp(), invocation_id=self.invocationId,
                     cadence=self.cadence, delivery_date=self.deliveryDate.isoformat(),
                     scope="reddit_enqueue", stage=stage, config_id=configId, outcome=outcome)
        if error is not None:
            event.update(exceptionFields(error, excluded))
            event["failure_count"] = 1
        event.update(fields)
        logger("roundup_producer " + json.dumps(event, sort_keys=True))

    @bestEffort
    def establish(self, configs):
        self.candidates = list(configs)
        self.emit("selection", "complete", candidate_configs=len(self.candidates))

    def occurrence(self, config):
        return next((i for i, candidate in enumerate(self.candidates or [])
                     if candidate is config and i not in self.terminals), None)

    @bestEffort
    def terminal(self, config, outcome, stage, error=None, excluded=()):
        occurrence = self.occurrence(config)
        if occurrence is None or outcome not in TERMINALS:
            self.integrityFailure = True
            return
        self.terminals[occurrence] = outcome
        if error is not None:
            self.failureCount += 1
            self.partial = True
        self.emit(stage, outcome, config.config_id, error, excluded, terminal_count=1)

    @bestEffort
    def committed(self, config, result):
        kind = result["kind"]
        if kind in {"recipient_cooldown", "already_finalized", "invalid_user"}:
            outcome = kind
        elif kind == "empty":
            outcome = "empty"
        elif kind == "long_waiting":
            outcome = "long_roundup"
        elif kind == "enqueued" and isinstance(result["existing"], bool):
            if result.get("state") == "expired":
                outcome = "expired"
            else:
                outcome = "already_active" if result["existing"] else "newly_queued"
        else:
            self.integrityFailure = True
            return
        self.terminal(config, outcome, "queue_handoff")

    @bestEffort
    def loadedConfigs(self, count):
        self.loaded = count
        self.emit("matcher_load", "complete", loaded_configs=count)

    @bestEffort
    def start(self, stage):
        self.stage = stage
        self.emit(stage, "started")

    @bestEffort
    def recovered(self, stage, error, component):
        self.partial = True
        self.failureCount += 1
        self.emit(stage, "recovered", error=error, component=component)

    @bestEffort
    def abort(self, error):
        self.aborted = True
        self.failureCount += 1
        self.emit(self.stage, "aborted", error=error)
        for index, config in enumerate(self.candidates or []):
            if index not in self.terminals:
                self.terminal(config, "shared_abort_unprocessed", self.stage)

    @bestEffort
    def recordSweep(self, result=None, error=None):
        self.stage = "long_sweep"
        self.sweep = {"status": "aborted", **dict.fromkeys(("created", "existing", "skipped", "failed", "recipient_cooldown"))}
        if result is not None:
            counts = {key: result[key] for key in ("created", "existing", "skipped", "failed")}
            counts["recipient_cooldown"] = result.get("recipient_cooldown", 0)
            if any(type(value) is not int or value < 0 for value in counts.values()):
                self.integrityFailure = True
            else:
                self.sweep.update(counts)
                self.sweep["status"] = "partial" if error is not None or self.sweep["failed"] else "complete"
        if error is not None:
            self.failureCount += 1
        self.emit("long_sweep", self.sweep["status"], error=error,
                  **{"sweep_" + key: value for key, value in self.sweep.items() if key != "status"})

    def status(self):
        if (self.candidates is None or self.aborted or self.integrityFailure
                or len(self.terminals) != len(self.candidates)
                or self.loaded + self.preflighted + Counter(self.terminals.values())["matcher_load_failure"] != len(self.candidates)
                or self.sweep["status"] in ("not_run", "aborted")):
            return "aborted"
        return "partial" if self.partial or self.sweep["status"] == "partial" else "complete"

    @bestEffort
    def finalize(self):
        if self.finalized:
            return
        self.finalized = True
        if self.sweep["status"] == "not_run":
            self.emit("long_sweep", "not_run")
        counts = Counter(self.terminals.values())
        self.emit("summary", self.status(), status=self.status(), started_at=self.startedAt,
                  ended_at=timestamp(), census_state="not_established" if self.candidates is None else "established",
                  candidate_configs=None if self.candidates is None else len(self.candidates),
                  loaded_configs=None if self.candidates is None else self.loaded,
                  terminal_counts={key: None if self.candidates is None else counts[key] for key in TERMINALS},
                  failure_events=self.failureCount, sweep=self.sweep)


_scoreRefreshReport = contextvars.ContextVar("roundupScoreRefreshReport", default=None)


@contextlib.contextmanager
def observeScoreRefresh(report):
    token = _scoreRefreshReport.set(report)
    try:
        yield
    finally:
        _scoreRefreshReport.reset(token)


def reportScoreRefreshRecovery(error):
    report = _scoreRefreshReport.get()
    if report is not None:
        report.recovered("score_refresh", error, "coordination")
