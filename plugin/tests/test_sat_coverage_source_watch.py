import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location(
    "sat_source_watch", Path(__file__).resolve().parents[1] / "tools/sat_source_watch.py"
)
watch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watch)


class CoverageTest(unittest.TestCase):
    a, b = "a" * 40, "b" * 40

    def report(self, kind="git", signal="UNCHANGED_SKIP", current=a, prior=None, review=None, **extra):
        source = {"id": "test", "kind": kind}
        checkpoint = {"head_sha": self.a, **(prior or {})}
        row = dict(id="test", status=signal, previous_sha=self.a, current_sha=current, **extra)
        return watch.annotate_coverage({"sources": [source]}, {"sources": {"test": checkpoint}},
                                      {"sources": [row]}, {"test": review} if review else None)

    def proof(self, current=a, result="PASS"):
        return dict(previous_sha=self.a, current_sha=current, result=result,
                    scope="Original content checked", evidence="reports/source-review.json")

    def test_exact_unreviewed_git_head_is_not_a_skip(self):
        r = self.report()
        self.assertEqual(r["sources"][0]["coverage_status"], "REVIEW")
        self.assertFalse(r["complete_content_cycle"])

    def test_skip_needs_a_prior_complete_review_of_the_same_revision(self):
        self.assertEqual(self.report(prior={"content_review": self.proof()})["sources"][0]["coverage_status"], "SKIP")
        self.assertEqual(self.report(prior={"content_review": self.proof(result="REVIEW")})["sources"][0]["coverage_status"], "REVIEW")
        self.assertEqual(self.report(kind="http-index", prior={"content_review": self.proof()})["sources"][0]["coverage_status"], "REVIEW")

    def test_no_pass_on_unavailable_or_partial_diff(self):
        for kwargs in ({"signal": "SOURCE_ERROR_NO_ADVANCE", "current": None},
                       {"signal": "CHANGED_REVIEW_REQUIRED", "candidate_list_truncated": True}):
            with self.subTest(kwargs=kwargs):
                r = self.report(review=self.proof(), **kwargs)
                self.assertEqual(r["sources"][0]["coverage_status"], "BLOCKED")
                self.assertFalse(r["safe_to_advance_after_explicit_review"])

    def test_exact_receipt_is_required_to_pass_changed_content(self):
        self.assertTrue(self.report(current=self.b, review=self.proof(self.b))["complete_content_cycle"])
        self.assertFalse(self.report(current=self.b, review=self.proof(self.b, "REVIEW"))["complete_content_cycle"])
        with self.assertRaisesRegex(ValueError, "observed source revisions"):
            self.report(current=self.b, review=self.proof())

    def test_rss_never_counts_as_complete_content_even_with_prior_pass(self):
        r = self.report(kind="rss-forum", prior={"content_review": self.proof()})
        self.assertEqual(r["sources"][0]["coverage_status"], "BLOCKED")
        with self.assertRaisesRegex(ValueError, "existing Cloud Browser"):
            self.report(kind="rss-forum", review=self.proof())

    def test_current_browser_evidence_is_independent_of_rss(self):
        receipt = self.proof(None)
        receipt.update(via="cloud-browser", reviewed_from="2026-11-24T07:52:00+00:00",
                       reviewed_until="2026-12-05T14:00:00+00:00", inventory_sha256="b"*64)
        r = self.report(kind="rss-forum", signal="SOURCE_ERROR_NO_ADVANCE", current=None, review=receipt)
        self.assertTrue(r["complete_content_cycle"])
        with self.assertRaisesRegex(ValueError, "last complete content checkpoint"):
            self.report(kind="rss-forum", current=None, review=receipt,
                        prior={"content_checkpoint": {"reviewed_until": "2026-12-01T14:00:00+00:00"}})


    def test_registered_recurring_source_requires_receipt_and_artwork_is_on_demand(self):
        def source(sid, cadence):
            return {"id": sid, "kind": "editorial-content", "cadence": cadence,
                    "role": "technical" if cadence == "each-cycle" else "artwork-lookup",
                    "url": "https://example.com/"}
        config = {"sources": [], "supplemental_sources": [
            source("satbeams", "each-cycle"), source("commons", "targeted"),
        ]}
        state = {"sources": {"satbeams": {}, "commons": {}}}
        report = watch.scan(config, state)
        self.assertEqual(report["coverage_counts"]["REVIEW"], 1)
        self.assertEqual(report["targeted_sources_not_requested"], ["commons"])
        self.assertFalse(report["complete_content_cycle"])
        pass_review = dict(result="PASS", previous_sha=None, current_sha="a"*64,
                           evidence="Full articles opened and reviewed", scope="Last two weeks")
        blocked = dict(result="BLOCKED", previous_sha=None, current_sha=None,
                       evidence="Needed artwork denied", scope="Current channel artwork")
        report = watch.scan(config, state, reviewed={"satbeams": pass_review, "commons": blocked})
        self.assertEqual(report["coverage_counts"], {"PASS": 1, "SKIP": 0, "BLOCKED": 1, "REVIEW": 0})
        self.assertFalse(report["safe_to_advance_after_explicit_review"])
        self.assertFalse(any("content_review" in row or "index_sha256" in row
                             for row in state["sources"].values()))
        self.assertEqual(state["sources"]["satbeams"]["last_result"], "PASS")
        self.assertEqual(state["sources"]["commons"]["last_result"], "BLOCKED")

    def test_supplemental_skip_needs_same_verified_inventory_and_scope(self):
        s = {"id": "test", "kind": "editorial-content"}
        a = "a"*64
        proof = dict(result="PASS", previous_sha=a, current_sha=a, evidence="Evidence", scope="scope one")
        config = {"sources": [s]}
        state = {"sources": {"test": {"content_review": proof}}}
        def check(**overrides):
            report = {"sources": [dict(id="test", status="CONTENT_INVENTORY_SUBMITTED",
                                       previous_sha=a, current_sha=a)]}
            return watch.annotate_coverage(config, state, report,
                                           {"test": {**proof, **overrides}})["sources"][0]["coverage_status"]
        self.assertEqual(check(), "SKIP")
        self.assertEqual(check(scope="scope two"), "PASS")
        self.assertEqual(check(result="REVIEW"), "REVIEW")
        with self.assertRaisesRegex(ValueError, "observed source revisions"):
            check(previous_sha="b"*64)


if __name__ == "__main__":
    unittest.main()
