import io
import json
from datetime import datetime, timezone
from email.message import Message
from email.utils import format_datetime
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import sat_source_watch as watch
from sat_access_source_watch import Access, Deferred, next_cycle, retry_after
import gioppygio_source_watch as gio
import linuxsat_source_watch as linux
import satdigitalne_source_watch as sat
from test_gioppygio_source_watch import HTML as gio_html
from test_satdigitalne_source_watch import HTML as sat_html
from test_linuxsat_source_watch import xml

class Clock:
    def __init__(self):
        self.now = 1796660000
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class Response(io.BytesIO):
    def __init__(self, url, data, status=200, **headers):
        super().__init__(data)
        self.status, self.url, self.headers = status, url, Message()
        for k, v in headers.items():
            self.headers[k.replace("_", "-")] = str(v)

    def geturl(self):
        return self.url


def reject(url, status, **headers):
    response = Response(url, b"", status, **headers)
    return HTTPError(url, status, "test", response.headers, response)


class AdaptiveScanTests(unittest.TestCase):
    def test_pacing_recovers_and_honours_server_minimum(self):
        clock = Clock()
        a = Access({"initial_interval_seconds": 2.5, "server_min_interval_seconds": 2.75},
                   {}, {}, clock=clock, sleep=clock.sleep)
        url = linux.RSS_URL
        a.before(url)
        a.observe(url, 200, 0.1)
        a.before(url)
        self.assertAlmostEqual(clock.sleeps[-1], 2.75)
        a.observe(url, 200, 4)
        self.assertGreater(a.state["interval"], 2.75)
        with self.assertRaises(Deferred):
            a.before(url)
        for _ in range(10):
            a.observe(url, 200, 0.1)
        self.assertAlmostEqual(a.state["interval"], 2.75)

    def test_retry_after_seconds_http_date_and_host_scope(self):
        clock, hosts = Clock(), {}
        a = Access({}, {}, hosts, clock=clock, sleep=clock.sleep)
        b = Access({}, {}, hosts, clock=clock, sleep=clock.sleep)
        url = "https://one.example/feed"
        stamp = format_datetime(datetime.fromtimestamp(clock.now+30, timezone.utc), usegmt=True)
        self.assertEqual(retry_after(stamp, clock.now), clock.now+30)
        with self.assertRaises(Deferred) as raised:
            a.observe(url, 429, headers={"Retry-After": stamp})
        self.assertEqual(raised.exception.not_before, clock.now+30)
        with self.assertRaises(Deferred):
            b.before("https://one.example/other")
        b.before("https://two.example/other")
        self.assertEqual(clock.sleeps, [])
        clock.now += 30
        with self.assertRaises(Deferred) as raised:
            b.observe(url, 429)
        self.assertGreaterEqual(raised.exception.not_before, next_cycle(clock.now))

    def test_adaptive_request_runs_all_supported_adapters_and_resumes_due_source(self):
        clock = Clock()
        specs = [
            ("forum", "rss-forum", linux.RSS_URL),
            ("git", "git", "https://github.com/x/y"),
            ("packages", "package-index", "https://github.com/oe-alliance/picons-feed"),
            ("gio", "site-index", gio.CATALOG_URL),
            ("sat", "http-index", sat.CATALOG_URL),
            ("editorial", "editorial-content", "https://news.example/"),
        ]
        config = {"scan_engine": {"editorial_discovery": True}, "sources": [
            dict(id=sid, kind=kind, url=url, source_group=sid, role="technical",
                 repo="oe-alliance/picons-feed" if sid == "packages" else "x/y",
                 branch="gh-pages" if sid == "packages" else "main", include_paths=["picons/"])
            for sid, kind, url in specs]}
        state = {"sources": {sid: {"url": url, "head_sha": "a"*40, "index_sha256": None}
                             for sid, _, url in specs}}
        requests = []
        def opener(request, timeout):
            url, method = request.full_url, request.get_method()
            requests.append((url, method))
            digest = '"stable"'
            if url == linux.RSS_URL and requests.count((url, method)) == 1:
                raise reject(url, 429, Retry_After=5)
            if method == "HEAD":
                return Response(url, b"", ETag=digest, Content_Length="1000")
            if url == linux.RSS_URL:
                payload = xml()
            elif url == gio.CATALOG_URL:
                payload = gio_html
            elif url == sat.CATALOG_URL:
                payload = sat_html
            elif "/branches/" in url:
                payload = json.dumps({"commit": {"sha": "b"*40}}).encode()
            elif "/compare/" in url:
                payload = b'{"status":"ahead","ahead_by":1,"total_commits":1,"files":[{"filename":"picons/logo.png","status":"added"}]}'
            elif url.endswith("/Packages"):
                payload = ("Package: example\nArchitecture: all\nVersion: 1\nFilename: one.ipk\n"
                           "Size: 1\nMD5Sum: " + "1"*32 + "\n").encode()
            elif url == "https://news.example/":
                payload = b'<a href="/news/demo">Article</a>'
                clock.now += 6
            else:
                raise AssertionError(url)
            return Response(url, payload, ETag=digest, Content_Length=len(payload))
        def factory(*args, **kwargs):
            return Access(*args, **kwargs, sleep=clock.sleep, connect=opener)
        result = watch.scan(config, state, access_factory=factory, clock=clock)
        self.assertEqual(requests[0][0], linux.RSS_URL)
        self.assertEqual(requests[-1][0], linux.RSS_URL)
        self.assertFalse(result["complete_content_cycle"])
        self.assertEqual(result["sources"][0]["coverage_status"], "BLOCKED")
        self.assertIn(("https://news.example/", "GET"), requests)
        self.assertTrue(any(x.endswith("/Packages") for x, _ in requests))
        self.assertTrue(any("/compare/" in x for x, _ in requests))
        self.assertTrue(any("gioppygio.it" in x and m == "HEAD" for x, m in requests))
        self.assertTrue(any("satdigitalne.cz" in x and m == "HEAD" for x, m in requests))
        self.assertFalse(any("attachment/" in x for x, _ in requests))

    def test_304_reuses_signal_not_content_claim_and_checkpoint_survives_reload(self):
        clock, calls = Clock(), []
        url = linux.RSS_URL
        def open_rss(request, timeout):
            calls.append(dict(request.header_items()))
            if len(calls) == 1:
                return Response(url, xml(), ETag='"r"')
            self.assertEqual(dict(request.header_items()).get("If-none-match"), '"r"')
            raise reject(url, 304)
        config = {"sources": [dict(id="forum", kind="rss-forum", url=url,
                                   role="signals", source_group="forum")]}
        state = {"sources": {"forum": {"url": url}}}
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "checkpoint.json"
            def f(*args, **kwargs):
                return Access(*args, **kwargs, sleep=clock.sleep, connect=open_rss)
            a = watch.scan(config, state, access_factory=f, clock=clock,
                           save_checkpoint=lambda: watch.write_checkpoint(p, state))
            recovered = watch.read_json(p)
            b = watch.scan(config, recovered, access_factory=f, clock=clock)
            self.assertEqual(a["sources"][0]["current_sha"], b["sources"][0]["current_sha"])
            self.assertEqual(b["sources"][0]["coverage_status"], "BLOCKED")
            self.assertNotIn("content_checkpoint", recovered["sources"]["forum"])

    def test_due_source_is_revisited_after_another_retry_makes_it_due(self):
        clock = Clock()
        start = clock.now
        sources = [{"id": "early"}, {"id": "other"}]
        rows = {
            "early": {"status": "SOURCE_PACING_NO_ADVANCE", "not_before": start + 5},
            "other": {"status": "SOURCE_PACING_NO_ADVANCE", "not_before": start},
        }
        visits = []
        def check(source):
            visits.append(source["id"])
            clock.now += 6
            return {"status": "CHECKED"}
        watch.revisit_deferred(sources, rows, check, clock, clock.sleep)
        self.assertEqual(visits, ["other", "early"])
        self.assertEqual(clock.sleeps, [])
        self.assertEqual(rows["early"]["retry_history"][-1]["result"], "CHECKED")
        self.assertGreaterEqual(rows["early"]["retry_history"][-1]["at"], start + 5)

    def test_scanner_waits_only_for_internal_pacing_and_records_exact_request(self):
        clock = Clock()
        start = clock.now
        paced, limited = "https://paced.example/list", "https://limited.example/list"
        config = {"scan_engine": {"editorial_discovery": True, "max_inline_gap_seconds": 3},
                  "sources": [dict(id=sid, kind="editorial-content", url=url, cadence="each-cycle")
                              for sid, url in (("paced", paced), ("limited", limited))]}
        state = {"sources": {"paced": {"access": {"interval": 5, "last_finished": start}},
                             "limited": {}}}
        calls = []
        def opener(request, timeout):
            url = request.full_url
            calls.append((url, clock.now))
            if url == limited:
                raise reject(url, 429, Retry_After=60)
            return Response(url, b'<a href="/news/demo">Article</a>')
        def factory(*args, **kwargs):
            return Access(*args, **kwargs, sleep=clock.sleep, connect=opener)
        result = watch.scan(config, state, access_factory=factory, clock=clock, queue_sleep=clock.sleep)
        x, y = result["sources"]
        self.assertEqual(calls, [(limited, start), (paced, start + 5)])
        self.assertEqual(clock.sleeps, [5])
        self.assertEqual(x["retry_history"][0]["request"], {"method": "GET", "url": paced})
        self.assertEqual(x["retry_history"][1]["result"], "EDITORIAL_INDEX_ONLY")
        self.assertEqual(y["http_status"], 429)
        self.assertEqual(y["not_before"], start + 60)
        self.assertEqual(y["defer_reason"], "server_window_pending")
        self.assertFalse(result["complete_content_cycle"])

    def test_pacing_wait_and_retry_are_bounded(self):
        clock = Clock()
        source = {"id": "repeat"}
        rows = {"repeat": {"status": "SOURCE_PACING_NO_ADVANCE", "not_before": clock.now + 2}}
        def check(_):
            return {"status": "SOURCE_PACING_NO_ADVANCE", "not_before": clock.now + 2}
        watch.revisit_deferred([source], rows, check, clock, clock.sleep)
        self.assertEqual(clock.sleeps, [2] * 4)
        self.assertEqual(rows["repeat"]["defer_reason"], "resume_budget_exhausted")
        self.assertEqual(len(rows["repeat"]["retry_history"]), 5)
        rows = {"repeat": {"status": "SOURCE_PACING_NO_ADVANCE", "not_before": clock.now + 13}}
        watch.revisit_deferred([source], rows, lambda _: self.fail("over budget"), clock, clock.sleep)
        self.assertEqual(rows["repeat"]["defer_reason"], "internal_wait_budget_exhausted")

    def test_cli_resume_due_reuses_report_and_only_checks_eligible_sources(self):
        clock = Clock()
        start = clock.now
        urls = {sid: f"https://{sid}.example/news" for sid in ("paced", "limited")}
        config = {
            "schema": 1,
            "scan_engine": {"editorial_discovery": True, "max_inline_gap_seconds": 3},
            "sources": [dict(id="settled", kind="git", repo="example/picons",
                             branch="main", include_paths=["logos"])],
            "supplemental_sources": [
                dict(id=sid, kind="editorial-content", url=url, cadence="each-cycle",
                     role="sat-evidence", incremental=True) for sid, url in urls.items()
            ],
        }
        baseline = "a" * 40
        state = {"schema": 1, "sources": {
            "settled": dict(repo="example/picons", branch="main", head_sha=baseline),
            "paced": dict(url=urls["paced"], access={"interval": 30, "last_finished": start}),
            "limited": dict(url=urls["limited"]),
        }}
        calls = []
        def head(repo, branch):
            calls.append((repo, clock.now))
            return baseline
        def opener(request, timeout):
            url = request.full_url
            calls.append((url, clock.now))
            if url == urls["limited"]:
                raise reject(url, 429, Retry_After=60)
            return Response(url, b'<a href="/news/demo">Article</a>')
        def factory(*args, **kwargs):
            return Access(*args, **kwargs, sleep=clock.sleep, connect=opener)
        scan = watch.scan
        def scan_with_fixtures(*args, **kwargs):
            return scan(*args, **kwargs, fetch_head=head, access_factory=factory,
                        clock=clock, queue_sleep=clock.sleep)
        with tempfile.TemporaryDirectory() as tmp, patch.object(watch, "scan", scan_with_fixtures):
            cfg, st, out = (Path(tmp) / name for name in ("config.json", "state.json", "report.json"))
            watch.write_checkpoint(cfg, config)
            watch.write_checkpoint(st, state)
            argv = ["sat_source_watch.py", "--config", str(cfg), "--state", str(st),
                    "--persist-state", "--output", str(out)]
            def run(resume=False):
                with patch.object(sys, "argv", argv + (["--resume-due", str(out)] if resume else [])):
                    self.assertEqual(watch.main(), 2)  # Discovery still isn't PASS.
                return {row["id"]: row for row in watch.read_json(out)["sources"]}
            initial = run()
            self.assertEqual(initial["paced"]["not_before"], start + 30)
            self.assertEqual(initial["limited"]["not_before"], start + 60)
            self.assertEqual(run(resume=True), initial)
            self.assertEqual(calls, [("example/picons", start), (urls["limited"], start)])
            clock.now += 31  # Another task consumed time, not an idle wait.
            resumed = run(resume=True)
            self.assertEqual(calls[-1], (urls["paced"], start + 31))
            self.assertEqual(resumed["settled"], initial["settled"])
            self.assertEqual(resumed["limited"], initial["limited"])
            self.assertEqual(resumed["paced"]["coverage_status"], "REVIEW")
            self.assertEqual([x["event"] for x in resumed["paced"]["retry_history"]],
                             ["deferred", "resume"])
            self.assertEqual(clock.sleeps, [])
            clock.now = start + 60
            repeated = run(resume=True)
            self.assertEqual(calls[-1], (urls["limited"], start + 60))
            self.assertEqual(repeated["limited"]["defer_reason"], "server_retry_budget_exhausted")
            self.assertGreaterEqual(repeated["limited"]["not_before"], next_cycle(clock.now))
            clock.now = repeated["limited"]["not_before"]
            self.assertEqual(run(resume=True), repeated)  # A new pass cannot reset the cycle budget.
            self.assertEqual(len(calls), 4)
            self.assertEqual(watch.read_json(st)["sources"]["settled"]["head_sha"], baseline)

    def test_completed_operation_does_not_repeat_after_restart(self):
        clock = Clock()
        url = "https://other.example/file"
        data = {"sources": {"example": {}}}
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/"checkpoint.json"
            a = Access({}, data["sources"]["example"], {}, clock=clock, sleep=clock.sleep,
                       save=lambda: watch.write_checkpoint(p, data))
            a.snapshot("head:file1", lambda:"actual checkpoint")
            with self.assertRaises(Deferred):
                a.observe(url, 429)
            reload = watch.read_json(p)["sources"]["example"]
            b = Access({}, reload, {}, clock=clock, sleep=clock.sleep)
            self.assertEqual(b.snapshot("head:file1", lambda:self.fail("re-read")), "actual checkpoint")
            with self.assertRaises(Deferred):
                b.before(url)

    def test_browser_records_exact_cursor_and_deduplicates_without_advancing(self):
        clock = Clock()
        forum = {"id": "forum", "kind": "rss-forum", "url": linux.RSS_URL}
        other = {"id": "other", "kind": "editorial-content", "url": "https://example.com/"}
        config = {"sources": [forum, other]}
        state = {"sources": {"forum": {}, "other": {}}}
        proof = "f"*64
        cursor = {"url": "https://www.linuxsat-support.com/thread/12345-topic/?pageNo=2",
                  "thread_id": 12345, "thread_page": 2}
        document = {"via": "cloud-browser", "http_status": 200, "cursor": cursor,
                    "verified": [{"id":"attachment:22", "kind":"attachment", "sha256":proof,
                                  "url":"https://www.linuxsat-support.com/cms/file-download/22/", "bytes":20}]}
        watch.content_record(config, state, "forum", progress=document, clock=clock)
        self.assertEqual(watch.content_record(config, state, "forum", clock=clock)["cursor"], cursor)
        self.assertEqual(watch.content_record(config, state, "other", permit={
            "cursor":{"url":"https://example.com/file.png"},"sha256":proof,"same_artifact":True},
            clock=clock)["status"], "SKIP_KNOWN_BYTES")
        with self.assertRaises(Deferred):
            watch.content_record(config, state, "forum",
                progress={"via":"cloud-browser","cursor":cursor,"http_status":429,"retry_after":300},
                clock=clock)
        self.assertNotIn("content_checkpoint", state["sources"]["forum"])
        self.assertEqual(state["sources"]["forum"]["access"]["not_before"], clock.now+300)
