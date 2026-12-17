from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from sat_closeout_source_watch import closeout

NOW = datetime(2026, 12, 17, 15, 45, tzinfo=timezone.utc).timestamp()
START = NOW - 300
FORUM = "linuxsat-e2-picons-forum"


class CloseoutTests(unittest.TestCase):
    def fixture(self):
        config = {"sources": [{"id": FORUM, "kind": "rss-forum",
                               "url": "https://www.linuxsat-support.com/"}],
                  "supplemental_sources": [
                      {"id": "editorial", "kind": "editorial-content",
                       "cadence": "each-cycle", "url": "https://news.example/"},
                      {"id": "rotation", "kind": "editorial-content",
                       "cadence": "targeted", "url": "https://rotating.example/"}]}
        state = {"sources": {
            FORUM: {"initial_audit": {"status": "INCOMPLETE"},
                    "content_resume_cursor": {"attachment_id": 39587, "thread_id": 125510}},
            "editorial": {"discovery_pending": [{"path": "/article/1", "reason": "old"},
                                               {"path": "/article/2"}]},
            "rotation": {"discovery_pending": [{"path": "/article/3"}]},
        }}
        report = {"status": "READ_ONLY_SOURCE_COMPARISON", "complete_content_cycle": False,
                  "deferred_queue": [], "sources": [
                      {"id": FORUM, "coverage_status": "BLOCKED", "candidates": [],
                       "content_resume_cursor": {"attachment_id": 39585}},
                      {"id": "editorial", "coverage_status": "REVIEW",
                       "candidates": [{"path": "/article/1", "reason": "new"}]},
                  ]}
        return config, state, report

    def test_empty_wire_queue_keeps_cursor_and_editorial_rotations_actionable(self):
        result = closeout(*self.fixture(), run_start=START, now=NOW)
        self.assertEqual(result["status"], "ACTION_REQUIRED")
        self.assertEqual(result["request_deferrals"], 0)
        self.assertEqual(result["editorial_queued_items"], 3)
        self.assertEqual(result["editorial_queued_sources"], 2)
        by_id = {row["id"]: row for row in result["pending_sources"]}
        self.assertEqual(by_id[FORUM]["required_cursor"]["attachment_id"], 39587)
        self.assertEqual(by_id["rotation"]["cadence"], "targeted")

    def test_future_wire_deferral_does_not_hide_unread_content(self):
        cfg, state, report = self.fixture()
        report["deferred_queue"] = [{"id": "editorial", "status": "SERVER_LIMIT_NO_ADVANCE",
                                     "defer_reason": "server_window_pending", "not_before": NOW + 60}]
        result = closeout(cfg, state, report, run_start=START, now=NOW)
        editorial = next(row for row in result["pending_sources"] if row["id"] == "editorial")
        self.assertEqual(editorial["state"], "ACTION_REQUIRED")
        state["sources"]["editorial"]["discovery_pending"] = []
        report["sources"][1]["candidates"] = []
        result = closeout(cfg, state, report, run_start=START, now=NOW)
        editorial = next(row for row in result["pending_sources"] if row["id"] == "editorial")
        self.assertEqual(editorial["state"], "BLOCKED")
        result = closeout(cfg, state, report, run_start=START, now=NOW + 61)
        editorial = next(row for row in result["pending_sources"] if row["id"] == "editorial")
        self.assertTrue(editorial["request_due"])
        self.assertEqual(editorial["state"], "ACTION_REQUIRED")

    def test_stops_require_exact_scope_and_current_run_observation(self):
        cfg, state, report = self.fixture()
        first = closeout(cfg, state, report, run_start=START, now=NOW)
        evidence = {row["id"]: {"stop": {
            "scope_sha256": row["scope_sha256"], "at": "2026-12-17T15:44:00Z",
            "step": "Open the saved source cursor", "result": "BROWSER_UNAVAILABLE",
            "detail": "Guest Cloud Browser failed to open this exact cursor; no alternate route used."}}
                    for row in first["pending_sources"]}
        result = closeout(cfg, state, report, run_start=START, now=NOW, evidence=evidence)
        self.assertEqual(result["status"], "INCOMPLETE_BLOCKED")
        self.assertEqual(result["blocked_sources"], 3)
        evidence[FORUM]["stop"]["at"] = "2026-12-17T15:01:00Z"
        with self.assertRaisesRegex(ValueError, "stale"):
            closeout(cfg, state, report, run_start=START, now=NOW, evidence=evidence)
        evidence[FORUM]["stop"]["at"] = "2026-12-17T15:44:00Z"
        state["sources"][FORUM]["content_resume_cursor"]["attachment_id"] += 1
        with self.assertRaisesRegex(ValueError, "stale"):
            closeout(cfg, state, report, run_start=START, now=NOW, evidence=evidence)

    def test_head_or_index_result_is_not_content_receipt(self):
        cfg, state, report = self.fixture()
        first = closeout(cfg, state, report, run_start=START, now=NOW)
        row = next(r for r in first["pending_sources"] if r["id"] == "editorial")
        receipt = {"item_id": row["unreviewed_items"][0]["id"],
                   "step": "GET editorial index", "at": "2026-12-17T15:44:00Z",
                   "result": "INDEX_ONLY"}
        with self.assertRaisesRegex(ValueError, "do not resolve content"):
            closeout(cfg, state, report, run_start=START, now=NOW,
                     evidence={"editorial": {"reviewed": [receipt]}})

    def test_persisted_editorial_disposition_supersedes_stale_report_delta(self):
        cfg, state, report = self.fixture()
        state["sources"]["editorial"]["discovery_pending"] = []
        first = closeout(cfg, state, report, run_start=START, now=NOW)
        row = next(r for r in first["pending_sources"] if r["id"] == "editorial")
        self.assertEqual(row["queued_items"], 0)
        del state["sources"]["editorial"]["discovery_pending"]
        fallback = closeout(cfg, state, report, run_start=START, now=NOW)
        row = next(r for r in fallback["pending_sources"] if r["id"] == "editorial")
        self.assertEqual(row["queued_items"], 1)

    def test_current_item_receipt_resolves_active_pass_without_false_pending(self):
        cfg, state, report = self.fixture()
        report["sources"][1]["coverage_status"] = "PASS"
        first = closeout(cfg, state, report, run_start=START, now=NOW)
        row = next(r for r in first["pending_sources"] if r["id"] == "editorial")
        receipts = [{"item_id": item["id"], "step": "Compare the full article",
                     "at": "2026-12-17T15:44:00Z", "result": "CONTENT_COMPARED"}
                    for item in row["unreviewed_items"]]
        result = closeout(cfg, state, report, run_start=START, now=NOW,
                          evidence={"editorial": {"reviewed": receipts}})
        self.assertNotIn("editorial", {p["id"] for p in result["pending_sources"]})

    def test_rights_reason_cannot_stop_unvisited_content_or_forum_cursor(self):
        cfg, state, report = self.fixture()
        first = closeout(cfg, state, report, run_start=START, now=NOW)
        evidence = {row["id"]: {"stop": {
            "scope_sha256": row["scope_sha256"], "at": "2026-12-17T15:44:00Z",
            "step": "Check rights for reviewed candidates", "result": "RIGHTS_UNCONFIRMED",
            "detail": "No verified redistribution terms for the reviewed materials."}}
                    for row in first["pending_sources"]}
        result = closeout(cfg, state, report, run_start=START, now=NOW, evidence=evidence)
        self.assertEqual(result["actionable_sources"], 3)
        self.assertEqual(result["blocked_sources"], 0)

    def test_complete_requires_engine_and_no_durable_work(self):
        cfg, state, report = self.fixture()
        state["sources"][FORUM] = {"initial_audit": {"status": "COMPLETE"}}
        state["sources"]["editorial"] = {}
        state["sources"]["rotation"] = {}
        for row in report["sources"]:
            row.update(coverage_status="SKIP", candidates=[])
        report["complete_content_cycle"] = True
        self.assertEqual(closeout(cfg, state, report, run_start=START, now=NOW)["status"], "COMPLETE")
        state["sources"]["editorial"]["discovery_pending"] = [{"path": "/old-still-pending"}]
        self.assertEqual(closeout(cfg, state, report, run_start=START, now=NOW)["status"], "ACTION_REQUIRED")


if __name__ == "__main__":
    unittest.main()
