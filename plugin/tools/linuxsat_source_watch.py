#!/usr/bin/env python3
"""Read-only public LinuxSat Enigma2 Picons forum RSS watcher.

The feed is a discovery hint, not a source of verified artwork or Enigma2 DVB
identities. Never log in, scrape protected posts, or download attachments.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

RSS_URL = "https://www.linuxsat-support.com/thread-list-rss-feed/19/"
BOARD_URL = "https://www.linuxsat-support.com/board/19-enigma2-picons/"
HOSTS = {"www.linuxsat-support.com", "linuxsat-support.com"}
MAX_RSS_BYTES = 512 * 1024
MAX_ITEMS = 150
USER_AGENT = "Warder-SAT-Picon-Source-Watch/1.1 (public RSS only)"
THREAD_RE = re.compile(r"^/thread/(\d+)(?:[-/].*)?$", re.I)
IPTV_RE = re.compile(r"\b(?:iptv|rakuten|samsung\s+tv)\b", re.I)
TERRESTRIAL_RE = re.compile(r"\b(?:dtt|dvb-t|terrestrial|tdt)\b", re.I)
SAT_RETRANSMISSION_RE = re.compile(
    r"\b(?:multistream|satellite|satellit[ea]|dtt\s+italia|9\s*°?\s*e|5\s*°?\s*w)\b", re.I
)


def discovery_category(title: str) -> str:
    """Classify by subject, never by the thread ID or contributor."""
    if IPTV_RE.search(title) or (TERRESTRIAL_RE.search(title) and not SAT_RETRANSMISSION_RE.search(title)):
        return "NOT_SAT_IGNORE"
    return "UNVERIFIED_FORUM_TOPIC"
DUPLICATE_GIOPPY = re.compile(r"gioppygio", re.I)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # Redirects must go through the same gate as the initial request.


def retry_deadline(value, now):
    """RFC 9110 delta-seconds or HTTP-date, never below the current time."""
    if not isinstance(value, str) or not value:
        return None
    try:
        value = value.strip()
        if re.fullmatch(r"[0-9]{1,14}", value):
            return now + int(value)
        parsed = parsedate_to_datetime(value)
        if parsed.tzinfo is not None:
            return max(now, parsed.timestamp())
    except (ValueError, TypeError, OverflowError):
        pass
    return None


def cycle_id(now):
    """Identify the existing fortnightly Bratislava cycle, without scheduling it."""
    local = datetime.fromtimestamp(now, ZoneInfo("Europe/Bratislava")) - timedelta(hours=8)
    anchor = datetime(2026, 12, 17).date()
    return (anchor + timedelta(days=((local.date() - anchor).days // 14) * 14)).isoformat()


class LinuxSatDeferred(Exception):
    def __init__(self, status, retry_this_run=False):
        super().__init__(status)
        self.status = status
        self.retry_this_run = retry_this_run


class AccessPolicy:
    def __init__(self, state, server_minimum=0, clock=time.time, sleep=time.sleep,
                 jitter=random.uniform):
        self.state, self.clock, self.sleep, self.jitter = state, clock, sleep, jitter
        self.minimum = max(0, server_minimum)

    def cycle(self):
        return cycle_id(self.clock())

    def gate(self):
        deadline = self.state.get("not_before", 0)
        if self.state.get("deferred_cycle") == self.cycle():
            raise LinuxSatDeferred("LINUXSAT_NEXT_CYCLE")
        if deadline > self.clock():
            raise LinuxSatDeferred("LINUXSAT_COOLDOWN", True)

    def before_request(self):
        self.gate()
        last = self.state.get("last_finished")
        if last is not None:
            gap = max(self.minimum, self.jitter(2, 3) * self.state.get("pace", 1))
            remaining = last + gap - self.clock()
            if remaining > 0:
                if remaining > 30:
                    raise LinuxSatDeferred("LINUXSAT_SERVER_INTERVAL", True)
                self.sleep(remaining)
        self.gate()

    def observe(self, status, elapsed=0, retry_after=None, headers=None):
        now = self.clock()
        self.state["last_finished"] = now
        pace = self.state.get("pace", 1)
        if status in {408, 429, 500, 502, 503, 504} or elapsed >= 4:
            self.state["pace"] = min(10, pace * 2)
        elif status in {200, 304}:
            self.state["pace"] = max(1, pace / 2)
        advertised = retry_deadline(retry_after, now)
        if headers and headers.get("RateLimit-Remaining") == "0":
            reset = headers.get("RateLimit-Reset", "")
            if re.fullmatch(r"[0-9]{1,14}", reset):
                advertised = max(advertised or 0, now + int(reset))
        if advertised is not None:
            self.state["not_before"] = max(self.state.get("not_before", 0), advertised)
        if status == 429:
            cycle = self.cycle()
            hits = self.state.get("rate_limits", 0) if self.state.get("rate_limit_cycle") == cycle else 0
            self.state.update(rate_limit_cycle=cycle, rate_limits=hits + 1,
                              not_before=max(self.state.get("not_before", 0),
                                             now + (60 if advertised is None else 0), advertised or 0))
            if hits:
                self.state["deferred_cycle"] = cycle
                raise LinuxSatDeferred("LINUXSAT_NEXT_CYCLE")
            raise LinuxSatDeferred("LINUXSAT_RATE_LIMITED", True)
        if advertised is not None and advertised > now and (
                status == 503 or 300 <= status < 400 and status != 304):
            raise LinuxSatDeferred("LINUXSAT_COOLDOWN", True)


def allowed_url(url, *, rss_only=False):
    parsed = urllib.parse.urlsplit(url)
    return (parsed.scheme == "https" and parsed.hostname in HOSTS
            and not parsed.username and not parsed.password and parsed.port in (None, 443)
            and (parsed.path == urllib.parse.urlsplit(RSS_URL).path if rss_only else
                 THREAD_RE.fullmatch(parsed.path) is not None
                 or parsed.path.startswith(("/board/19-", "/cms/file-download/", "/attachment/"))
                 or parsed.path == urllib.parse.urlsplit(RSS_URL).path))


def fetch_rss(policy=None, cache=None, opener=None):
    """Fetch only public RSS, with bounded sequential redirects and conditional GET."""
    policy = policy if policy is not None else AccessPolicy({})
    cache = cache if cache is not None else {}
    opener = opener if opener is not None else urllib.request.build_opener(NoRedirect)
    url, visited = RSS_URL, set()
    for _ in range(4):
        if not allowed_url(url, rss_only=True) or url in visited:
            raise ValueError("Unexpected or repeated LinuxSat RSS redirect")
        visited.add(url)
        headers = {"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/xml;q=0.9"}
        if cache.get("url") == url and cache.get("snapshot"):
            for key, header in (("etag", "If-None-Match"), ("last_modified", "If-Modified-Since")):
                if cache.get(key):
                    headers[header] = cache[key]
        policy.before_request()
        started = policy.clock()
        try:
            request = urllib.request.Request(url, headers=headers)
            with opener.open(request, timeout=25) as response:
                if response.geturl() != url:
                    raise ValueError("LinuxSat RSS redirect escaped the pacing gate")
                payload = response.read(MAX_RSS_BYTES + 1)
                policy.observe(response.status, policy.clock() - started,
                               response.headers.get("Retry-After"), response.headers)
                if len(payload) > MAX_RSS_BYTES:
                    raise ValueError("LinuxSat RSS larger than safety limit")
                return payload, {k: response.headers.get(h) for k, h in (
                    ("etag", "ETag"), ("last_modified", "Last-Modified"))}, url
        except urllib.error.HTTPError as error:
            with error:
                policy.observe(error.code, policy.clock() - started,
                               error.headers.get("Retry-After"), error.headers)
                if error.code == 304 and cache.get("url") == url and cache.get("snapshot"):
                    return None, {}, url
                if error.code not in {301, 302, 303, 307, 308} or not error.headers.get("Location"):
                    raise
                url = urllib.parse.urljoin(url, error.headers["Location"])
        except (urllib.error.URLError, TimeoutError, OSError):
            policy.observe(408, policy.clock() - started)
            raise
    raise ValueError("Too many LinuxSat RSS redirects")


def record_content_progress(entry, progress, policy):
    """Record the existing guest-browser cursor without advancing reviewed coverage."""
    cursor = progress["cursor"]
    if not isinstance(cursor, dict) or not allowed_url(cursor["url"]):
        raise ValueError("Invalid LinuxSat resume URL")
    for field in ("board_page", "thread_id", "thread_page", "post_id", "attachment_id"):
        if field in cursor and cursor[field] is not None and (
                type(cursor[field]) is not int or cursor[field] < 1):
            raise ValueError("Invalid LinuxSat cursor field: " + field)
    status = progress.get("http_status")
    if type(status) is not int or not 100 <= status <= 599:
        raise ValueError("Invalid observed HTTP status")
    entry["content_resume_cursor"] = cursor
    policy.observe(status, retry_after=progress.get("retry_after"))


def parse_rss(payload: bytes) -> list[dict[str, str]]:
    if not payload or len(payload) > MAX_RSS_BYTES:
        raise ValueError("Missing or oversized LinuxSat RSS feed")
    if b"<!DOCTYPE" in payload.upper() or b"<!ENTITY" in payload.upper():
        raise ValueError("Untrusted XML document type declaration")
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:
        raise ValueError("Invalid LinuxSat RSS XML") from exc
    entries = root.findall("./channel/item")
    if root.tag != "rss" or not entries or len(entries) > MAX_ITEMS:
        raise ValueError("LinuxSat must return a complete bounded public RSS feed")
    result: dict[str, dict[str, str]] = {}
    for item in entries:
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        updated = (item.findtext("pubDate") or "").strip()
        if not title or not link or not updated:
            raise ValueError("LinuxSat RSS item missing title, link or date")
        parsed = urllib.parse.urlsplit(link)
        if parsed.scheme != "https" or parsed.hostname not in HOSTS:
            raise ValueError("Unexpected LinuxSat RSS item URL")
        match = THREAD_RE.match(parsed.path)
        if not match:
            raise ValueError("Cannot map LinuxSat item to thread identity")
        thread_id = match.group(1)
        row = {
            "thread_id": thread_id, "title": title[:180],
            "url": f"https://www.linuxsat-support.com/thread/{thread_id}/",
            "updated": updated[:100],
            "category": discovery_category(title),
            "duplicate_of": "gioppygio-sat-snp" if DUPLICATE_GIOPPY.search(title) else "",
        }
        previous = result.get(thread_id)
        if previous is None:
            result[thread_id] = row
            continue
        try:
            is_newer = parsedate_to_datetime(updated) > parsedate_to_datetime(previous["updated"])
        except (ValueError, TypeError):
            is_newer = False
        if is_newer:
            result[thread_id] = row
    return sorted(result.values(), key=lambda x: x["thread_id"])


def scan_source(source: dict, baseline: dict, read_feed=None, *, policy=None) -> dict:
    if source.get("url") != RSS_URL or baseline.get("url") != RSS_URL:
        raise ValueError("Untrusted LinuxSat RSS URL")
    if read_feed is None:
        cache = baseline.get("rss_cache", {})
        payload, validators, url = fetch_rss(policy, cache)
        if payload is None:
            snapshot = cache["snapshot"]
            payload_sha = cache["payload_sha256"]
        else:
            snapshot = {"threads": parse_rss(payload)}
            payload_sha = hashlib.sha256(payload).hexdigest()
            baseline["rss_cache"] = {"url": url, "snapshot": snapshot,
                                     "payload_sha256": payload_sha, **validators}
    else:
        payload = read_feed()
        snapshot = {"threads": parse_rss(payload)}
        payload_sha = hashlib.sha256(payload).hexdigest()
    items = snapshot["threads"]
    current = hashlib.sha256(json.dumps(
        snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")).hexdigest()
    old = baseline.get("index_sha256")
    if old == current and baseline.get("snapshot") == snapshot:
        status, changes = "UNCHANGED_SKIP", []
    elif old is None:
        status = "INITIAL_BASELINE_REVIEW_REQUIRED"
        changes = [
            {"thread_id": x["thread_id"], "title": x["title"], "url": x["url"],
             "reason": "initial forum RSS entry",
             "duplicate_of": x["duplicate_of"]}
            for x in items if x["category"] == "UNVERIFIED_FORUM_TOPIC"
        ]
    else:
        status = "CHANGED_REVIEW_REQUIRED"
        older = {x["thread_id"]: x for x in
                 (baseline.get("snapshot") or {}).get("threads", [])}
        changes = [
            {"thread_id": x["thread_id"], "title": x["title"], "url": x["url"],
             "reason": "new or updated forum RSS entry",
             "duplicate_of": x["duplicate_of"]}
            for x in items if x["category"] == "UNVERIFIED_FORUM_TOPIC"
            and older.get(x["thread_id"]) != x
        ]
        if not changes:
            changes = [{"reason": "RSS window changed but no new eligible SAT topic"}]
    return {
        "id": source["id"], "url": source["url"],
        "role": source["role"], "source_group": source["source_group"],
        "previous_sha": old, "current_sha": current, "status": status,
        "changed_path_count": len(changes), "rss_items_seen": len(items),
        "candidates": changes[:100], "candidate_list_truncated": len(changes) > 100,
        "snapshot": snapshot,
        "payload_sha256": payload_sha, "public_metadata_only": True, "no_attachment_download": True,
        "identity_note": "Forum update is not proof of a new SAT logo or service reference.",
    }
