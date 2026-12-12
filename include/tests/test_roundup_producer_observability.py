import datetime
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from roundup.producer_observability import ProducerReport, exceptionFields


class ProducerReportTest(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.report = ProducerReport("daily", datetime.date(2026, 10, 3),
                                     lambda line: self.events.append(json.loads(line.split(" ", 1)[1])))
        self.config = SimpleNamespace(config_id=17)

    def sweep(self):
        self.report.recordSweep(dict(created=0, existing=0, skipped=0, failed=0))

    def testRealIdFailureAndBoundedSingleLineMessage(self):
        self.report.establish([self.config])
        self.report.terminal(self.config, "matcher_load_failure", "matcher_load", ValueError("bad matcher\n" + "x" * 2500))
        event = self.events[-1]
        self.assertEqual(17, event["config_id"])
        self.assertEqual("ValueError", event["exception_type"])
        self.assertTrue(event["exception_message"].startswith("bad matcher "))
        self.assertEqual(2000, len(event["exception_message"]))
        self.assertTrue(event["exception_message_truncated"])
        self.assertEqual(1, event["failure_count"])
        self.assertIsNotNone(datetime.datetime.fromisoformat(event["timestamp"]).tzinfo)
        self.assertEqual("reddit_enqueue", event["scope"])
        self.assertEqual("2026-10-03", event["delivery_date"])

    def testKnownBodyAndCredentialExclusionsRetainContext(self):
        fields = exceptionFields(RuntimeError("write failed: private-body password=credential postgres://u:pw@host"), ["private-body"])
        self.assertEqual("write failed: [omitted] password=[omitted] postgres://u:[omitted]@host", fields["exception_message"])

    def testBrokenExceptionFormattingAndLoggerAreBestEffort(self):
        class BrokenError(Exception):
            def __str__(self):
                raise RuntimeError("format failure")
        self.assertEqual("BrokenError", exceptionFields(BrokenError())["exception_type"])
        self.report.logger = Mock(side_effect=RuntimeError("sink down"))
        self.report.establish([self.config])
        self.report.terminal(self.config, "newly_queued", "queue_handoff")
        self.sweep()
        self.report.finalize()
        self.assertEqual({0: "newly_queued"}, self.report.terminals)

    def testRepeatedObjectOccurrencesAndExactCounts(self):
        self.report.establish([self.config, self.config])
        self.report.loadedConfigs(2)
        self.report.terminal(self.config, "newly_queued", "queue_handoff")
        self.report.terminal(self.config, "already_active", "queue_handoff")
        self.sweep()
        self.report.finalize()
        summary = self.events[-1]
        self.assertEqual("complete", summary["status"])
        self.assertEqual(2, sum(summary["terminal_counts"].values()))
        self.assertEqual(0, summary["terminal_counts"]["empty"])
        self.assertEqual(1, summary["terminal_counts"]["already_active"])
        self.report.finalize()
        self.assertEqual(1, sum(e["stage"] == "summary" for e in self.events))

    def testDuplicateTerminalAndIncompleteAccountingAbort(self):
        self.report.establish([self.config])
        self.sweep()
        self.assertEqual("aborted", self.report.status())
        self.report.terminal(self.config, "empty", "queue_handoff")
        self.report.terminal(self.config, "empty", "queue_handoff")
        self.assertEqual("aborted", self.report.status())
        self.assertEqual(1, len(self.report.terminals))

    def testPreCensusFailureHasUnknownTotals(self):
        self.report.abort(RuntimeError("selection unavailable"))
        self.report.finalize()
        self.assertIsNone(self.events[-1]["candidate_configs"])
        self.assertEqual("not_established", self.events[-1]["census_state"])
        self.assertEqual("aborted", self.events[-1]["status"])

    def testSharedAbortPreservesEarlierSuccess(self):
        other = SimpleNamespace(config_id=18)
        self.report.establish([self.config, other])
        self.report.terminal(self.config, "newly_queued", "queue_handoff")
        self.report.start("shared_fetch")
        self.report.abort(RuntimeError("fetch unavailable"))
        self.report.finalize()
        self.assertEqual({0: "newly_queued", 1: "shared_abort_unprocessed"}, self.report.terminals)
        self.assertEqual("not_run", self.events[-1]["sweep"]["status"])

    def testRecoveredFailureMakesResultPartialWithoutFailedTerminal(self):
        self.report.establish([])
        self.report.recovered("score_refresh", RuntimeError("claim unavailable"), "coordination")
        self.sweep()
        self.assertEqual("partial", self.report.status())
        self.assertEqual({}, self.report.terminals)

    def testPartialSweepRetainsCountsAndUnknownFailureDoesNotInventCounts(self):
        self.report.establish([])
        self.report.recordSweep(dict(created=2, existing=1, skipped=0, failed=1), RuntimeError("one group"))
        self.assertEqual("partial", self.report.status())
        self.assertEqual(2, self.report.sweep["created"])
        self.report.recordSweep(error=RuntimeError("unknown"))
        self.assertEqual("aborted", self.report.status())
        self.assertIsNone(self.report.sweep["created"])

    def testUnknownCommittedResultCannotBecomeSuccessOrThrow(self):
        self.report.establish([self.config])
        self.report.loadedConfigs(1)
        self.report.committed(self.config, {"kind": "unexpected", "existing": False})
        self.sweep()
        self.assertEqual("aborted", self.report.status())
        self.assertEqual({}, self.report.terminals)

    def testPostgresRowDetailAndBearerCredentialAreExcluded(self):
        fields = exceptionFields(ValueError("constraint failed\nDETAIL: Failing row contains (private-body).\nauthorization=Bearer private-token"))
        self.assertIn("constraint failed", fields["exception_message"])
        self.assertNotIn("private-body", fields["exception_message"])
        self.assertNotIn("private-token", fields["exception_message"])
