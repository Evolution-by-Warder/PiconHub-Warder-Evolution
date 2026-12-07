"""Offline regression for the existing SAT manager; never connects to LinuxSat."""
from datetime import datetime, timezone
from email.message import Message
from email.utils import formatdate
from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "plugin/tools"))
import linuxsat_source_watch as forum
import sat_source_watch as manager

NOW = datetime(2026, 12, 17, 7, tzinfo=timezone.utc).timestamp()
FEED = b"""<rss><channel><item><title>A SAT topic</title>
<link>https://www.linuxsat-support.com/thread/146546/</link>
<pubDate>Mon, 07 Dec 2026 10:00:00 GMT</pubDate></item></channel></rss>"""
SOURCE = {"id": manager.LINUXSAT_ID, "url": forum.RSS_URL, "role": "discovery",
          "source_group": "linuxsat", "kind": "rss-forum"}


class Clock:
    def __init__(self):
        self.now, self.waits = NOW, []

    def advance(self, seconds):
        self.now += seconds

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.advance(seconds)

    def policy(self, state, minimum=0):
        return forum.AccessPolicy(state, minimum, lambda: self.now, self.sleep, lambda *_: 2.5)


class Response(BytesIO):
    def __init__(self, request, headers):
        super().__init__(FEED)
        self.url = request.full_url
        self.headers = headers
        self.status = 200

    def geturl(self):
        return self.url


class Opener:
    def __init__(self, *steps):
        self.steps, self.requests = list(steps), []

    def open(self, request, timeout):
        self.requests.append(request)
        status, fields = self.steps.pop(0)
        headers = Message()
        for key, value in fields.items():
            headers[key] = value
        if status != 200:
            raise HTTPError(request.full_url, status, "fixture", headers, BytesIO())
        return Response(request, headers)


class AdaptiveWatchTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.state = {}
        self.policy = self.clock.policy(self.state)

    def test_normal_first_request_and_overload_recovery(self):
        self.policy.before_request()
        self.assertEqual(self.clock.waits, [])
        self.policy.observe(200)
        self.policy.before_request()
        self.policy.observe(200, elapsed=4)
        self.policy.before_request()
        self.policy.observe(503)
        self.policy.before_request()
        self.policy.observe(200)
        self.policy.before_request()
        self.assertEqual(self.clock.waits, [2.5, 5, 10, 5])

    def test_obeys_published_minimum_without_idling_for_long_limit(self):
        self.policy.observe(200)
        with self.assertRaisesRegex(forum.LinuxSatDeferred, "LINUXSAT_SERVER_INTERVAL"):
            self.clock.policy(self.state, 75).before_request()
        self.assertEqual(self.clock.waits, [])
        self.clock.advance(75)
        self.clock.policy(self.state, 75).before_request()
        self.assertEqual(self.clock.waits, [])

    def test_429_embargo_delays_and_second_429_defers_existing_cycle(self):
        with self.assertRaisesRegex(forum.LinuxSatDeferred, "LINUXSAT_RATE_LIMITED"):
            self.policy.observe(429, retry_after="120")
        self.assertEqual(self.state["not_before"], NOW + 120)
        self.clock.advance(119)
        with self.assertRaisesRegex(forum.LinuxSatDeferred, "LINUXSAT_COOLDOWN"):
            self.policy.before_request()
        self.clock.advance(1)
        self.policy.before_request()
        with self.assertRaisesRegex(forum.LinuxSatDeferred, "LINUXSAT_NEXT_CYCLE"):
            self.policy.observe(429, retry_after=formatdate(NOW + 360, usegmt=True))
        self.assertEqual(self.state["not_before"], NOW + 360)
        self.clock.advance(600)
        with self.assertRaisesRegex(forum.LinuxSatDeferred, "LINUXSAT_NEXT_CYCLE"):
            self.policy.before_request()
        self.clock.now = NOW + 14 * 86400
        self.policy.before_request()
        self.assertEqual(self.clock.waits, [])

    def test_date_retry_after_and_invalid_value_fallback(self):
        self.assertEqual(forum.retry_deadline(formatdate(NOW + 60, usegmt=True), NOW), NOW + 60)
        self.assertEqual(forum.retry_deadline(formatdate(NOW - 60, usegmt=True), NOW), NOW)
        for value in (None, "-3", "anything"):
            self.assertIsNone(forum.retry_deadline(value, NOW))
        with self.assertRaises(forum.LinuxSatDeferred):
            self.policy.observe(429)
        self.assertEqual(self.state["not_before"], NOW + 60)

    def test_advertised_limit_and_retry_after_on_redirect(self):
        other = forum.RSS_URL.replace("www.linuxsat", "linuxsat")
        opener = Opener((302, {"Location": other, "Retry-After": "100"}))
        with self.assertRaisesRegex(forum.LinuxSatDeferred, "LINUXSAT_COOLDOWN"):
            forum.fetch_rss(self.policy, opener=opener)
        self.assertEqual(len(opener.requests), 1)
        self.assertEqual(self.clock.waits, [])
        self.clock.advance(100)
        headers = {"RateLimit-Remaining": "0", "RateLimit-Reset": "42"}
        self.assertEqual(forum.fetch_rss(self.policy, opener=Opener((200, headers)))[0], FEED)
        self.assertEqual(self.state["not_before"], NOW + 142)

    def test_redirects_are_paced_and_loop_or_other_host_never_requested(self):
        other = forum.RSS_URL.replace("www.linuxsat", "linuxsat")
        opener = Opener((302, {"Location": other}), (302, {"Location": forum.RSS_URL}))
        with self.assertRaisesRegex(ValueError, "Unexpected or repeated"):
            forum.fetch_rss(self.policy, opener=opener)
        self.assertEqual(len(opener.requests), 2)
        self.assertEqual(self.clock.waits, [2.5])
        blocked = Opener((302, {"Location": "https://example.test/"}))
        with self.assertRaises(ValueError):
            forum.fetch_rss(self.policy, opener=blocked)
        self.assertEqual(len(blocked.requests), 1)

    def test_conditional_304_keeps_cache_without_promoting_approved_state(self):
        entry = {"url": forum.RSS_URL, "index_sha256": None}
        opener = Opener((200, {"ETag": '"abc"', "Last-Modified": "Mon, 07 Dec 2026 10:00:00 GMT"}),
                        (304, {}))
        with patch.object(forum.urllib.request, "build_opener", return_value=opener):
            first = forum.scan_source(SOURCE, entry, policy=self.policy)
            second = forum.scan_source(SOURCE, entry, policy=self.policy)
        request = opener.requests[-1]
        self.assertEqual(request.get_header("If-none-match"), '"abc"')
        self.assertTrue(request.get_header("If-modified-since"))
        self.assertEqual(first, second)
        self.assertIsNone(entry["index_sha256"])
        self.assertFalse("content_checkpoint" in entry)

    def test_manager_persists_block_before_remaining_sources_and_does_not_retry_early(self):
        cursor = {"url": "https://www.linuxsat-support.com/thread/146546/", "thread_id": 146546}
        entry = {"url": forum.RSS_URL, "index_sha256": None, "content_resume_cursor": cursor}
        state = {"sources": {manager.LINUXSAT_ID: entry, "after": {"head_sha": "a" * 40}}}
        another = {"id": "after", "kind": "git", "repo": "other/repo", "branch": "main",
                   "role": "source", "source_group": "other"}
        config = {"sources": [SOURCE, another]}
        with tempfile.TemporaryDirectory() as output:
            path = Path(output) / "state.json"

            def after(*_):
                saved = json.loads(path.read_text())
                self.assertEqual(saved["sources"][manager.LINUXSAT_ID]["content_resume_cursor"], cursor)
                self.assertEqual(saved["sources"][manager.LINUXSAT_ID]["access"]["not_before"], NOW + 180)
                return "a" * 40

            opener = Opener((429, {"Retry-After": "180"}))
            with patch.object(forum.urllib.request, "build_opener", return_value=opener):
                args = dict(fetch_head=after, save_checkpoint=lambda: manager.write_checkpoint(path, state),
                            linuxsat_policy=self.clock.policy)
                result = manager.scan(config, state, **args)
                self.assertEqual(result["sources"][0]["signal_status"], "LINUXSAT_RATE_LIMITED")
                result = manager.scan(config, json.loads(path.read_text()), **args)
            self.assertEqual(len(opener.requests), 1)
            self.assertEqual(result["sources"][0]["signal_status"], "LINUXSAT_COOLDOWN")
            self.assertEqual(result["sources"][0]["coverage_status"], "BLOCKED")
            self.assertEqual(result["sources"][1]["signal_status"], "UNCHANGED_SKIP")
            self.assertFalse(result["safe_to_advance_after_explicit_review"])
            self.assertEqual(self.clock.waits, [])

    def test_guest_observation_rejects_other_hosts_and_keeps_exact_resume_point(self):
        entry = {}
        cursor = {"url": "https://www.linuxsat-support.com/thread/146546/", "thread_id": 146546}
        with self.assertRaises(ValueError):
            forum.record_content_progress(entry, {"cursor": {"url": "https://example.test/"},
                                                  "http_status": 429}, self.policy)
        with self.assertRaises(forum.LinuxSatDeferred):
            forum.record_content_progress(entry, {"cursor": cursor, "http_status": 429}, self.policy)
        self.assertEqual(entry["content_resume_cursor"], cursor)
        self.assertNotIn("content_checkpoint", entry)

    def test_committed_partial_audit_remains_blocked_and_preserves_inventory(self):
        config, state = manager.read_json(manager.CONFIG), manager.read_json(manager.STATE)
        manager.validate(config, state)
        entry = state["sources"][manager.LINUXSAT_ID]
        checkpoint = manager.read_json(ROOT / entry["partial_content_evidence"])
        all_threads = [tid for row in checkpoint["board"]["pages_home_order"].values() for tid in row]
        self.assertEqual(len(set(all_threads)), 787)
        self.assertEqual(all_threads[238], entry["content_resume_cursor"]["thread_id"])
        self.assertEqual(len(checkpoint["attachments_actually_verified"]), 43)
        self.assertFalse(checkpoint["baseline_advanced"])
        self.assertFalse(checkpoint["complete_content_cycle"])
        self.assertEqual(checkpoint["status"], "BLOCKED")


if __name__ == "__main__":
    unittest.main()
