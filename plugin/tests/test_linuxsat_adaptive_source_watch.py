"""Preserve the LinuxSat-specific guarantees while exercising the common transport."""
from pathlib import Path
import tempfile
import unittest

from test_adaptive_source_watch import Access, Deferred, Clock, Response, reject, xml
import linuxsat_source_watch as forum
import sat_source_watch as manager

SOURCE = {"id": manager.LINUXSAT_ID, "url": forum.RSS_URL, "role": "discovery",
          "source_group": "linuxsat", "kind": "rss-forum", "initial_interval_seconds": 2.5}


class LinuxSatSharedAccessTests(unittest.TestCase):
    def test_redirect_is_paced_and_retry_after_is_respected(self):
        clock, requests = Clock(), []
        alt = forum.RSS_URL.replace("www.linuxsat", "linuxsat")
        def opener(request, timeout):
            requests.append(request.full_url)
            raise reject(request.full_url, 302, Location=alt, Retry_After=100)
        engine = Access(SOURCE, {}, {}, clock=clock, sleep=clock.sleep, connect=opener)
        with self.assertRaises(Deferred) as err:
            forum.scan_source(SOURCE, {"url": forum.RSS_URL}, access=engine)
        self.assertEqual(err.exception.not_before, clock.now+100)
        self.assertEqual(requests, [forum.RSS_URL])
        self.assertEqual(clock.sleeps, [])

    def test_rss_does_not_follow_same_domain_nonfeed_or_auth_redirects(self):
        for target in ("https://www.linuxsat-support.com/login/",
                       "https://example.test/thread-list-rss-feed/19/"):
            with self.subTest(target=target):
                clock, requests = Clock(), []
                def opener(request, timeout):
                    requests.append(request.full_url)
                    raise reject(request.full_url, 302, Location=target)
                engine = Access(SOURCE, {}, {}, clock=clock, sleep=clock.sleep, connect=opener)
                with self.assertRaisesRegex(ValueError, "Unexpected redirect|adapter allowlist"):
                    forum.scan_source(SOURCE, {"url": forum.RSS_URL}, access=engine)
                self.assertEqual(requests, [forum.RSS_URL])

    def test_browser_resume_evidence_is_checkpointed_before_other_portals(self):
        clock = Clock()
        cursor = {"url": "https://www.linuxsat-support.com/thread/146546/", "thread_id": 146546}
        entry = {"url": forum.RSS_URL, "index_sha256": None, "content_resume_cursor": cursor}
        state = {"sources": {manager.LINUXSAT_ID: entry, "after": {"head_sha": "a"*40}}}
        another = {"id": "after", "kind": "git", "repo": "other/repo", "branch": "main",
                   "role": "source", "source_group": "other"}
        config = {"sources": [SOURCE, another]}
        with tempfile.TemporaryDirectory() as output:
            path = Path(output) / "state.json"
            def after(*_):
                saved = manager.read_json(path)
                self.assertEqual(saved["sources"][manager.LINUXSAT_ID]["content_resume_cursor"], cursor)
                self.assertEqual(saved["sources"][manager.LINUXSAT_ID]["access"]["not_before"], clock.now+180)
                return "a"*40
            def reject_rss(request, timeout):
                raise reject(request.full_url, 429, Retry_After=180)
            def factory(*args, **kwargs):
                return Access(*args, **kwargs, connect=reject_rss, sleep=clock.sleep)
            result = manager.scan(config, state, fetch_head=after, access_factory=factory,
                                  save_checkpoint=lambda: manager.write_checkpoint(path, state),
                                  clock=clock)
            self.assertEqual(result["sources"][0]["signal_status"], "SERVER_LIMIT_NO_ADVANCE")
            self.assertEqual(result["sources"][0]["coverage_status"], "BLOCKED")
            self.assertFalse(result["safe_to_advance_after_explicit_review"])
            self.assertEqual(clock.sleeps, [])

    def test_committed_partial_audit_remains_blocked_and_preserves_inventory(self):
        config, state = manager.read_json(manager.CONFIG), manager.read_json(manager.STATE)
        manager.validate(config, state)
        entry = state["sources"][manager.LINUXSAT_ID]
        checkpoint = manager.read_json(manager.ROOT / entry["partial_content_evidence"])
        threads = [tid for row in checkpoint["board"]["pages_home_order"].values() for tid in row]
        self.assertEqual(len(set(threads)), 787)
        audit = entry["initial_audit"]
        self.assertEqual(audit["threads_inventoried"], len(set(threads)))
        self.assertEqual(audit["first_pages_read"] + audit["first_pages_not_read"], len(set(threads)))
        self.assertIn(entry["content_resume_cursor"]["thread_id"], threads)
        self.assertGreaterEqual(audit["first_pages_read"], checkpoint["board"]["first_pages_read"])
        self.assertEqual(audit["verified_attachments"], len(checkpoint["attachments_actually_verified"]))
        self.assertEqual(len(checkpoint["attachments_actually_verified"]), 43)
        self.assertFalse(checkpoint["baseline_advanced"])
        self.assertFalse(checkpoint["complete_content_cycle"])
        self.assertEqual(checkpoint["status"], "BLOCKED")
        self.assertNotIn("content_checkpoint", entry)
