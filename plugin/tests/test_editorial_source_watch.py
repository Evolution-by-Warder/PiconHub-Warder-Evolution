import pathlib
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
import sat_source_watch as watch


class EditorialQueueTest(unittest.TestCase):
    def setUp(self):
        self.src = {"id": "test-editorial", "kind": "editorial-content",
                    "url": "https://example.com/"}
        self.config = {"sources": [self.src], "scan_engine": {"editorial_discovery": True}}
        self.entry = {"index_sha256": "a" * 64, "verified_content": {},
                      "content_checkpoint": {"review": "retain"}}
        self.state = {"sources": {self.src["id"]: self.entry}, "scan_engine": {}}

    def scan(self, links):
        class FixtureAccess:
            def __init__(self, *args, **kwargs):
                pass

            def conditional(self, url, headers, parse):
                return parse("".join(f'<a href="{path}">{label}</a>'
                                     for path, label in links).encode())
        return watch.scan(self.config, self.state, access_factory=FixtureAccess,
                          clock=lambda: 1800000000)["sources"][0]

    def record(self, decision=None, status=200, receipt_path="/a", observed=None):
        data = {"cursor": {"url": "https://example.com/a"}, "http_status": status}
        if receipt_path:
            data["verified"] = [{"id": "article-a", "url": "https://example.com" + receipt_path,
                                 "kind": "article", "sha256": "1" * 64}]
        if decision:
            data["discovery_disposition"] = {"decision": decision, "reason": "Synthetic proof"}
        if observed:
            data["observed_url"] = observed
        return watch.content_record(self.config, self.state, self.src["id"],
                                    progress=data, clock=lambda: 1800000000)

    def pending(self):
        return [(x["path"], x["title"]) for x in self.entry["discovery_pending"]]

    def test_unchanged_rotated_and_retitled_items_are_preserved(self):
        self.scan([("/a", "A"), ("/b", "B")])
        self.assertEqual(self.scan([("/a", "A"), ("/b", "B")])["candidates"], [])
        self.scan([("/b", "B++"), ("/c", "C")])
        self.assertEqual(self.pending(), [("/a", "A"), ("/b", "B++"), ("/c", "C")])
        self.assertEqual(self.entry["content_checkpoint"], {"review": "retain"})

    def test_discovery_not_capped_at_100(self):
        result = self.scan([(f"/{n}", str(n)) for n in range(120)])
        self.assertEqual(len(result["candidates"]), 120)
        self.assertEqual(len(self.pending()), 120)

    def test_full_queue_fails_closed_before_overwriting_snapshot(self):
        self.scan([("/a", "A"), ("/b", "B")])
        original = self.entry["last_discovery"].copy()
        with patch.object(watch, "EDITORIAL_PENDING_LIMIT", 2):
            row = self.scan([("/c", "C")])
        self.assertEqual(row["coverage_status"], "BLOCKED")
        self.assertEqual(self.entry["last_discovery"], original)
        self.assertEqual(self.pending(), [("/a", "A"), ("/b", "B")])
        self.assertEqual(self.scan([("/c", "C")])["candidates"], [{"path": "/c", "title": "C"}])

    def test_requires_exact_observed_proof_for_reviewed(self):
        self.scan([("/a", "A"), ("/b", "B")])
        self.record()
        for kwargs in ({"receipt_path": "/b"}, {"observed": "https://example.com/b"},
                       {"status": 404, "receipt_path": None}):
            with self.assertRaises(ValueError):
                self.record("REVIEWED", **kwargs)
        self.assertEqual(self.pending(), [("/a", "A"), ("/b", "B")])
        self.record("REVIEWED")
        self.assertEqual(self.pending(), [("/b", "B")])
        self.assertEqual(self.entry["discovery_dispositions"][0]["sha256"], ["1" * 64])

    def test_disposed_path_does_not_repeat_without_new_signal(self):
        self.scan([("/a", "A"), ("/b", "B")])
        self.record("OUT_OF_SCOPE", receipt_path=None)
        self.scan([("/b", "B")])
        self.scan([("/a", "A"), ("/b", "B")])
        self.assertEqual(self.pending(), [("/b", "B")])
        self.scan([("/a", "New title"), ("/b", "B")])
        self.assertEqual(self.pending(), [("/b", "B"), ("/a", "New title")])

    def test_full_disposition_ledger_does_not_drop_item(self):
        self.scan([("/a", "A")])
        with patch.object(watch, "EDITORIAL_DISPOSITION_LIMIT", 0):
            with self.assertRaises(ValueError):
                self.record("OUT_OF_SCOPE", receipt_path=None)
        self.assertEqual(self.pending(), [("/a", "A")])

