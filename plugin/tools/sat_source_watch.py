#!/usr/bin/env python3
"""Change-only, read-only upstream picon source watcher for one Warder SAT cycle.

Never downloads package binaries, alters artwork, or publishes production archives.
An --advance requires separately reviewed candidates and explicit execution.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from html.parser import HTMLParser
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
LINUXSAT_ID = "linuxsat-e2-picons-forum"
CONFIG = ROOT / "reports/sat-manager/sources.json"
STATE = ROOT / "reports/sat-manager/source-watch-state.json"
SHA = re.compile(r"^[0-9a-f]{40}$")
REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
if str(Path(__file__).parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).parent))
from sat_access_source_watch import Access, Deferred, https_host, valid_interval

CANDIDATE_EXT = {".png", ".svg", ".tv", ".radio", ".xml", ".csv", ".json", ".txt"}


def read_json(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("Expected object: " + str(path))
    return value


def supplemental_sources(config):
    return config.get("supplemental_sources", [])


def active_sources(config, reviewed=None):
    """Recurring sources are mandatory, artwork sources join only when targeted."""
    return config["sources"] + [
        s for s in supplemental_sources(config)
        if s["cadence"] == "each-cycle" or s["id"] in (reviewed or {})
    ]


def validate(config: dict, state: dict) -> None:
    if config.get("schema") != 1 or state.get("schema") != 1:
        raise ValueError("Unexpected schema")
    sources = config.get("sources")
    if not isinstance(sources, list) or not sources:
        raise ValueError("Expected registered sources")
    rules = config.get("scan_engine", {})
    if not isinstance(rules, dict) or any(
            key in rules and not valid_interval(rules[key])
            for key in ("default_interval_seconds", "max_inline_gap_seconds",
                        "slow_response_seconds", "backoff_seconds")):
        raise ValueError("Invalid shared scan policy")
    if type(rules.get("retries_per_cycle", 1)) is not int or not 0 <= rules.get("retries_per_cycle", 1) <= 3:
        raise ValueError("Invalid retry budget")
    hour = rules.get("next_cycle_hour", 8)
    if type(hour) is not int or not 0 <= hour <= 23:
        raise ValueError("Invalid regular cycle hour")
    for item in sources + supplemental_sources(config):
        if any(key in item and not valid_interval(item[key])
               for key in ("initial_interval_seconds", "server_min_interval_seconds")):
            raise ValueError("Invalid source pacing: " + item["id"])
    ids = set()
    for item in sources:
        sid = item["id"]
        if sid in ids:
            raise ValueError("Duplicate source: " + sid)
        ids.add(sid)
        baseline = state.get("sources", {}).get(sid)
        if not isinstance(baseline, dict):
            raise ValueError("Missing source baseline: " + sid)
        if item["kind"] == "rss-forum":
            from linuxsat_source_watch import RSS_URL
            if (sid != "linuxsat-e2-picons-forum" or item.get("url") != RSS_URL
                    or baseline.get("url") != RSS_URL):
                raise ValueError("Untrusted LinuxSat RSS source: " + sid)
            old_sha = baseline.get("index_sha256")
            if old_sha is not None and not re.fullmatch(r"[0-9a-f]{64}", old_sha):
                raise ValueError("Invalid LinuxSat RSS checkpoint")
            continue
        if item["kind"] == "site-index":
            from gioppygio_source_watch import CATALOG_URL as GIOPPY_URL
            if (sid != "gioppygio-sat-snp" or item.get("url") != GIOPPY_URL
                    or baseline.get("url") != GIOPPY_URL):
                raise ValueError("Untrusted GioppyGio source URL: " + sid)
            index_sha = baseline.get("index_sha256")
            if index_sha is not None and not re.fullmatch(r"[0-9a-f]{64}", index_sha):
                raise ValueError("Invalid GioppyGio catalogue hash")
            continue
        if item["kind"] == "http-index":
            from satdigitalne_source_watch import CATALOG_URL
            if (sid != "satdigitalne-sat-picons" or item.get("url") != CATALOG_URL
                    or baseline.get("url") != CATALOG_URL):
                raise ValueError("Untrusted external source URL: " + sid)
            index_sha = baseline.get("index_sha256")
            if index_sha is not None and not re.fullmatch(r"[0-9a-f]{64}", index_sha):
                raise ValueError("Invalid HTML catalogue fingerprint")
            continue
        repo, branch = item["repo"], item["branch"]
        if not REPO.fullmatch(repo) or not branch:
            raise ValueError("Unsafe source: " + sid)
        if not SHA.fullmatch(baseline.get("head_sha", "")):
            raise ValueError("Missing verified source baseline: " + sid)
        if baseline["repo"] != repo or baseline["branch"] != branch:
            raise ValueError("Source identity does not match baseline: " + sid)
        if item["kind"] not in ("git", "package-index"):
            raise ValueError("Unsupported source kind: " + sid)
        if not item["include_paths"] or any(p.startswith("/") or ".." in p for p in item["include_paths"]):
            raise ValueError("Unsafe source path filters: " + sid)

    for item in supplemental_sources(config):
        sid = item["id"]
        target = urllib.parse.urlsplit(item["url"])
        if (sid in ids or not re.fullmatch(r"[a-z0-9-]+", sid)
                or target.scheme != "https" or not target.hostname or target.username
                or item.get("kind") != "editorial-content"
                or (item.get("browser_only", False) is not False and (item.get("browser_only") is not True or sid != "ihad-picons-forum" or target.hostname != "i-have-a-dreambox.com"))
                or item.get("cadence") not in {"each-cycle", "targeted"}
                or (item["cadence"] == "targeted") != (item["role"] == "artwork-lookup")
                or not item.get("incremental")):
            raise ValueError("Invalid supplemental source: " + sid)
        ids.add(sid)
        baseline = state.get("sources", {}).get(sid)
        if not isinstance(baseline, dict) or baseline.get("url") != item["url"]:
            raise ValueError("Missing or mismatched supplemental checkpoint: " + sid)
        sha = baseline.get("index_sha256")
        if sha is not None and not re.fullmatch(r"[a-f0-9]{64}", sha):
            raise ValueError("Invalid supplemental checkpoint hash: " + sid)


def api(path: str, access=None) -> dict:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "Warder-SAT-Picon-Source-Watch/1.0",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = "Bearer " + token
    url = "https://api.github.com" + path
    if access is not None and "/branches/" in path:
        return access.conditional(url, headers, lambda raw: {"commit": {"sha": json.loads(raw)["commit"]["sha"]}},
                                  key="git_head", limit=4_000_000)
    req = urllib.request.Request(url, headers=headers)
    with (urllib.request.urlopen(req, timeout=35) if access is None else access.open(req, timeout=35)) as response:
        raw = response.read(4_000_001)
    if len(raw) > 4_000_000:
        raise RuntimeError("Too large GitHub API response; review manually")
    return json.loads(raw)


def branch_head(repo: str, branch: str, access=None) -> str:
    b = urllib.parse.quote(branch, safe="")
    response = api("/repos/" + repo + "/branches/" + b, access)
    head = response["commit"]["sha"]
    if not SHA.fullmatch(head):
        raise ValueError("Invalid source head SHA")
    return head


def compare(repo: str, old: str, new: str, access=None) -> dict:
    response = api("/repos/" + repo + "/compare/" + old + "..." + new + "?per_page=100", access)
    result = {k: response[k] for k in ("status", "ahead_by", "total_commits") if k in response}
    result["files"] = [{"filename": f["filename"], "status": f.get("status")} for f in response["files"]]
    return result


def read_package_index(repo: str, revision: str, access=None) -> bytes:
    if repo != "oe-alliance/picons-feed" or not SHA.fullmatch(revision):
        raise ValueError("Untrusted package index identity")
    url = f"https://raw.githubusercontent.com/{repo}/{revision}/Packages"
    req = urllib.request.Request(url, headers={"Accept": "text/plain", "Cache-Control": "no-cache"})
    with (urllib.request.urlopen(req, timeout=35) if access is None else access.open(req, timeout=35)) as response:
        if response.geturl() != url or response.status != 200:
            raise ValueError("Unverified package index response")
        raw = response.read(2_000_001)
        length = response.headers.get("Content-Length")
    if len(raw) > 2_000_000 or (length is not None and int(length) != len(raw)):
        raise ValueError("Incomplete or oversized package index")
    return raw


def parse_package_index(raw: bytes) -> dict:
    entries, fields, last = {}, {}, None
    for line in raw.decode("utf-8").splitlines() + [""]:
        if not line.strip():
            if fields:
                if not all(fields.get(k) for k in ("Package", "Architecture", "Version", "Filename", "Size", "MD5Sum")):
                    raise ValueError("Incomplete package stanza")
                if not re.fullmatch(r"[0-9]+", fields["Size"]) or not re.fullmatch(r"[0-9a-fA-F]{32}", fields["MD5Sum"]):
                    raise ValueError("Invalid package size or checksum")
                key = (fields["Package"], fields["Architecture"])
                if key in entries:
                    raise ValueError("Duplicate package identity")
                entries[key] = fields
                fields, last = {}, None
            continue
        if line.startswith((" ", "\t")) and last:
            fields[last] += "\n" + line.strip()
            continue
        key, sep, value = line.partition(":")
        if not sep or not re.fullmatch(r"[A-Za-z0-9-]+", key) or key in fields:
            raise ValueError("Invalid package field")
        fields[key] = value.strip()
        last = key
    if not entries:
        raise ValueError("Empty package index")
    return entries


def compare_package_indices(repo: str, old: str, new: str, fetch) -> dict:
    raw_old, raw_new = fetch(repo, old), fetch(repo, new)
    before, after = parse_package_index(raw_old), parse_package_index(raw_new)
    changes = []
    for key in sorted(before.keys() | after.keys()):
        a, b = before.get(key, {}), after.get(key, {})
        if a != b:
            changes.append({"package": key[0], "architecture": key[1],
                            "status": "modified" if a and b else "added" if b else "removed",
                            "fields": {k: [a.get(k), b.get(k)] for k in sorted(a.keys() | b.keys())
                                       if a.get(k) != b.get(k)}})
    return {
        "status": "CHANGED_REVIEW_REQUIRED" if changes else "UNCHANGED_SKIP",
        "changed_path_count": int(bool(changes)),
        "candidates": [{"path": "Packages", "status": "modified"}] if changes else [],
        "package_changes": changes,
        "package_counts": [len(before), len(after)],
        "index_sha256": [hashlib.sha256(raw).hexdigest() for raw in (raw_old, raw_new)],
    }


def candidate(path: str, source: dict) -> bool:
    if not any(path == p or path.startswith(p) for p in source["include_paths"]):
        return False
    if source["kind"] == "package-index":
        return path == "Packages"
    return Path(path).suffix.lower() in CANDIDATE_EXT


INCOMPLETE_COMPARISONS = {
    "SOURCE_ERROR_NO_ADVANCE", "DIVERGED_REVIEW_NO_ADVANCE",
    "COMPARISON_TRUNCATED_REVIEW_NO_ADVANCE", "METADATA_INCOMPLETE_REVIEW_NO_ADVANCE",
    "SOURCE_PACING_NO_ADVANCE", "SERVER_COOLDOWN_NO_ADVANCE", "SERVER_LIMIT_NO_ADVANCE",
    "SERVER_UNAVAILABLE_NO_ADVANCE",
}


def content_review(row, review):
    """Bind the operator's content decision to the exact observed before/after pair."""
    if not isinstance(review, dict) or review.get("result") not in {"PASS", "REVIEW", "BLOCKED"}:
        raise ValueError("Expected a PASS, REVIEW or BLOCKED content review")
    if ((review.get("previous_sha"), review.get("current_sha")) !=
            (row["previous_sha"], row["current_sha"])):
        raise ValueError("Content review does not match the observed source revisions")
    if (not isinstance(review.get("evidence"), str) or not review["evidence"].strip()
            or not isinstance(review.get("scope"), str) or not review["scope"].strip()):
        raise ValueError("Content review requires scope and evidence")
    return review


def forum_review(baseline, answer):
    """Keep the Cloud Browser watermark independent of RSS availability."""
    if answer.get("via") != "cloud-browser":
        raise ValueError("LinuxSat content requires the existing Cloud Browser, never RSS")
    if not re.fullmatch(r"[a-f0-9]{64}", str(answer.get("inventory_sha256", ""))):
        raise ValueError("LinuxSat review needs a SHA-256 of the reviewed post and attachment inventory")
    start, end = (datetime.fromisoformat(answer[k]) for k in ("reviewed_from", "reviewed_until"))
    if start.utcoffset() is None or end.utcoffset() is None or start >= end:
        raise ValueError("LinuxSat review requires an ordered, timezone-aware interval")
    if (answer["result"] == "PASS" and
            baseline.get("initial_audit", {}).get("status") == "INCOMPLETE" and
            answer.get("initial_audit_complete") is not True):
        raise ValueError("LinuxSat initial audit must be explicitly complete, not just inventoried")
    old = baseline.get("content_checkpoint")
    if old and start != datetime.fromisoformat(old["reviewed_until"]):
        raise ValueError("LinuxSat review must start at the last complete content checkpoint")


def annotate_coverage(config, state, report, reviewed=None):
    """Do not promote a branch tip, HEAD response or RSS fingerprint to content coverage."""
    known = {s["id"]: s for s in active_sources(config, reviewed)}
    observed = [row["id"] for row in report["sources"]]
    if not known or len(observed) != len(known) or set(observed) != known.keys():
        raise ValueError("Content coverage must account for each source exactly once")
    reviewed = {} if reviewed is None else reviewed
    if not isinstance(reviewed, dict) or reviewed.keys() - known.keys():
        raise ValueError("Content reviews must be keyed by registered source ID")
    for row in report["sources"]:
        sid = row["id"]
        kind = known[sid]["kind"]
        baseline = state["sources"][sid]
        prior = baseline.get("content_review") or {}
        row["signal_status"] = row["status"]
        if kind == "editorial-content":
            answer = reviewed.get(sid)
            if answer is None and row["status"] in INCOMPLETE_COMPARISONS:
                result, reason = "BLOCKED", "Discovery transport is incomplete; no reviewed content receipt"
            elif answer is None:
                result, reason = "REVIEW", "No current reviewed content inventory for this registered source"
            else:
                answer = content_review(row, answer)
                if answer["result"] == "PASS" and not re.fullmatch(r"[a-f0-9]{64}", str(row["current_sha"])):
                    raise ValueError("A supplemental PASS requires an exact SHA-256 content inventory")
                row["content_review"] = answer
                if (answer["result"] == "PASS" and prior.get("result") == "PASS"
                        and row["current_sha"] == row["previous_sha"] == prior.get("current_sha")
                        and answer["scope"] == prior.get("scope")):
                    result, reason = "SKIP", "Complete prior content review matches this exact inventory and scope"
                else:
                    result, reason = answer["result"], answer["scope"]
        elif kind == "rss-forum" and sid in reviewed:
            answer = content_review(row, reviewed[sid])
            forum_review(baseline, answer)
            row["content_review"] = answer
            result, reason = answer["result"], answer["scope"]
        elif (row["status"] in INCOMPLETE_COMPARISONS or not row["current_sha"]
                or row.get("candidate_list_truncated")):
            result, reason = "BLOCKED", "Source access or the comparison is incomplete"
        elif sid in reviewed:
            answer = content_review(row, reviewed[sid])
            row["content_review"] = answer
            result, reason = answer["result"], answer["scope"]
        elif kind == "rss-forum":
            result, reason = "BLOCKED", "Public post bodies and permitted attachments require the existing Cloud Browser"
        elif ((kind in ("git", "package-index") or
               (kind in ("http-index", "site-index") and row["status"] == "UNCHANGED_SKIP"
                and re.fullmatch(r"[a-f0-9]{64}", str(row["current_sha"]))))
              and row["current_sha"] == row["previous_sha"]
              and prior.get("result") == "PASS" and prior.get("current_sha") == row["current_sha"]
              and isinstance(prior.get("evidence"), str) and prior["evidence"].strip()
              and isinstance(prior.get("scope"), str) and prior["scope"].strip()):
            result, reason = "SKIP", "Exact source revision already has a complete content review"
        else:
            result, reason = "REVIEW", "Discovery data only, or an earlier complete content review is missing"
        row["coverage_status"], row["coverage_reason"] = result, reason
    report["complete_content_cycle"] = all(r["coverage_status"] in {"PASS", "SKIP"} for r in report["sources"])
    report["safe_to_advance_after_explicit_review"] = report["complete_content_cycle"]
    report["needs_manual_review"] = not report["complete_content_cycle"]
    report["coverage_counts"] = {s: sum(r["coverage_status"] == s for r in report["sources"])
                                 for s in ("PASS", "SKIP", "BLOCKED", "REVIEW")}
    return report


class PublicIndex(HTMLParser):
    """Only stable public navigation signals, never a content-review receipt."""
    def __init__(self, base):
        super().__init__()
        self.base, self.links, self.href, self.label = base, {}, None, []

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        self.href = None
        self.label = []
        href = dict(attrs).get("href")
        if href:
            url = urllib.parse.urljoin(self.base, href)
            path = urllib.parse.urlsplit(url)
            if (path.scheme == "https" and path.netloc == urllib.parse.urlsplit(self.base).netloc
                    and not path.query and path.path != "/"):
                self.href = path.path

    def handle_data(self, data):
        if self.href:
            self.label.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.href:
            label = " ".join(" ".join(self.label).split())[:160]
            if label and len(self.links) < 400:
                self.links[self.href] = label
            self.href = None


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def editorial_signal(source, access):
    url = source.get("discovery_url", source["url"])
    def parse(raw):
        parser = PublicIndex(url)
        parser.feed(raw.decode("utf-8", errors="replace"))
        if not parser.links:
            raise ValueError("No readable public navigation links; not content coverage")
        return {"sha256": fingerprint(parser.links), "links": parser.links}
    return access.conditional(url, {"User-Agent": "Warder-SAT-Picon-Source-Watch/2.0"}, parse)


DEFERRED_STATUSES = {
    "SOURCE_PACING_NO_ADVANCE", "SERVER_COOLDOWN_NO_ADVANCE",
    "SERVER_LIMIT_NO_ADVANCE", "SERVER_UNAVAILABLE_NO_ADVANCE",
}


def revisit_deferred(sources, rows, scan_one, clock, sleep, *, idle_seconds=12.0):
    """Retry due work in order without resetting budgets between passes."""
    internal = "SOURCE_PACING_NO_ADVANCE"
    idle_left = idle_seconds
    resumes = {}
    stalled = {}
    server_resumed = set()
    history = {}
    for source in sources:
        sid = source["id"]
        row = rows[sid]
        events = row.get("retry_history", [])
        if events:
            history[sid] = list(events)
            attempts = [event for event in events if event["event"] == "resume"]
            resumes[sid] = len(attempts)
            stalled[sid] = 0
            for event in attempts:
                stalled[sid] = (0 if event.get("progressed") else stalled[sid]
                                if event.get("pacing_deadline_moved") else stalled[sid] + 1)
            if any(event["previous_status"] != internal for event in attempts):
                server_resumed.add(sid)
        elif row.get("not_before") is not None and row["status"] in DEFERRED_STATUSES:
            history[sid] = [dict(event="deferred", at=row.get("deferred_at", clock()), status=row["status"],
                                 not_before=row["not_before"],
                                 **({"request": row["deferred_request"]} if "deferred_request" in row else {}))]
    while True:
        now = clock()
        pending = []
        for source in sources:
            sid = source["id"]
            row = rows[sid]
            due = row.get("not_before")
            if due is None or row["status"] not in DEFERRED_STATUSES:
                continue
            if (resumes.get(sid, 0) >= 64 or stalled.get(sid, 0) >= 4):
                row["defer_reason"] = "resume_budget_exhausted"
            elif row["status"] != internal and sid in server_resumed:
                row["defer_reason"] = "server_retry_budget_exhausted"
            elif due <= now:
                pending.append((due, source))
            elif row["status"] == internal and due - now <= idle_left:
                pending.append((due, source))
            else:
                row["defer_reason"] = ("internal_wait_budget_exhausted" if row["status"] == internal
                                       else "server_window_pending")
        if not pending:
            break
        due, source = min(pending, key=lambda pair: pair[0])
        if due > now:
            # Only internal pacing entries may reach this branch; re-evaluate all
            # deadlines after sleeping so no server wait or out-of-order retry slips in.
            gap = due - now
            sleep(gap)
            idle_left -= gap
            if clock() <= now:
                rows[source["id"]]["defer_reason"] = "clock_did_not_advance"
                break
            continue
        sid = source["id"]
        previous = rows[sid]
        resumes[sid] = resumes.get(sid, 0) + 1
        if previous["status"] != internal:
            server_resumed.add(sid)
        entry = dict(event="resume", at=now, previous_status=previous["status"], not_before=due)
        if "deferred_request" in previous:
            entry["request"] = previous["deferred_request"]
        next_row = scan_one(source)
        rows[sid] = next_row
        progressed = next_row.get("checkpoints_added", 0) > 0
        # Another row on this host may have pushed the true gate later. A
        # rearranged future slot isn't a repeated failed request.
        pacing_deadline_moved = (not progressed and next_row["status"] == internal
                                and next_row["not_before"] > due
                                and next_row.get("access_gate_only", False))
        if progressed:
            stalled[sid] = 0
        elif not pacing_deadline_moved:
            stalled[sid] = stalled.get(sid, 0) + 1
        entry.update(result=next_row["status"], finished_at=clock(),
                     progressed=progressed, pacing_deadline_moved=pacing_deadline_moved)
        if "not_before" in next_row:
            entry["next_not_before"] = next_row["not_before"]
        if "deferred_request" in next_row:
            entry["next_request"] = next_row["deferred_request"]
        history[sid].append(entry)
    for sid, events in history.items():
        rows[sid]["retry_history"] = events


EDITORIAL_PENDING_LIMIT = 1000
EDITORIAL_DISPOSITION_LIMIT = 4000


def merge_editorial_pending(existing, discovered, dispositions=None):
    """Keep ordered unresolved paths; reopen only for a new index signal."""
    if not isinstance(existing, list) or not isinstance(discovered, list):
        raise ValueError("Invalid editorial discovery queue")
    if dispositions is None:
        dispositions = []
    if not isinstance(dispositions, list):
        raise ValueError("Invalid editorial disposition ledger")
    latest = {}
    for record in dispositions:
        candidate = record.get("candidate") if isinstance(record, dict) else None
        if (not isinstance(candidate, dict) or not isinstance(record.get("path"), str)
                or candidate.get("path") != record["path"]
                or record.get("decision") not in ("REVIEWED", "OUT_OF_SCOPE")):
            raise ValueError("Invalid editorial disposition record")
        latest[record["path"]] = candidate.get("title", "")
    by_path = {}
    for is_new, batch in ((False, existing), (True, discovered)):
        for item in batch:
            path = item.get("path") if isinstance(item, dict) else None
            if (not isinstance(path, str) or not path.startswith("/")
                    or path.startswith("//") or "?" in path or "#" in path
                    or not isinstance(item.get("title"), str) or not item["title"].strip()):
                raise ValueError("Invalid editorial discovery path or title")
            if is_new and path not in by_path and path in latest and latest[path] == item["title"]:
                continue
            by_path[path] = item
            if len(by_path) > EDITORIAL_PENDING_LIMIT:
                raise ValueError("Editorial discovery queue is full; disposition required")
    return list(by_path.values())


def editorial_disposition(entry, source, progress, url, observed, status, receipts, clock):
    """Return one proof-backed queue removal without mutating state."""
    if "discovery_disposition" not in progress:
        return None
    d = progress["discovery_disposition"]
    if (source["kind"] != "editorial-content" or not isinstance(d, dict)
            or set(d) != {"decision", "reason"}
            or d["decision"] not in ("REVIEWED", "OUT_OF_SCOPE")
            or not isinstance(d["reason"], str) or not d["reason"].strip()
            or len(d["reason"]) > 500):
        raise ValueError("Invalid explicit editorial discovery disposition")
    parsed = urllib.parse.urlsplit(url)
    if observed != url or parsed.query or not 200 <= status < 300:
        raise ValueError("Editorial disposition requires the exact successfully observed URL")
    queue = entry.get("discovery_pending", [])
    matches = [item for item in queue if item["path"] == parsed.path]
    if len(matches) != 1:
        raise ValueError("Editorial disposition requires exactly one queued path")
    digests = sorted({rec["sha256"] for _, rec in receipts if rec["url"] == observed})
    if d["decision"] == "REVIEWED" and not digests:
        raise ValueError("Reviewed editorial discovery requires an exact-URL content receipt")
    history = entry.get("discovery_dispositions", [])
    if not isinstance(history, list) or len(history) >= EDITORIAL_DISPOSITION_LIMIT:
        raise ValueError("Editorial disposition ledger is full or invalid")
    record = dict(path=parsed.path, url=observed, decision=d["decision"], reason=d["reason"].strip(),
                  candidate=matches[0], sha256=digests,
                  recorded_at=datetime.fromtimestamp(clock(), timezone.utc).isoformat())
    return [item for item in queue if item["path"] != parsed.path], history + [record]


def scan(config: dict, state: dict, fetch_head=branch_head, fetch_compare=compare,
         fetch_package_index=read_package_index, reviewed=None, *, save_checkpoint=lambda: None,
         access_factory=Access, clock=time.time, queue_sleep=time.sleep,
         resume_report=None) -> dict:
    report = {"schema": 1, "manager": "Warder SAT Picon Manager",
              "status": "READ_ONLY_SOURCE_COMPARISON", "no_picon_publication": True,
        "no_ipk_build": True, "sources": []}
    rules = config.get("scan_engine", {})
    hosts = state.setdefault("scan_engine", {}).setdefault("hosts", {})
    def scan_one(source):
        sid, kind = source["id"], source["kind"]
        entry = state["sources"][sid]
        def work_size():
            work = entry.get("in_progress", {})
            return len(work) + sum(len(value["visited"]) for name, value in work.items()
                                   if name.startswith("permanent_redirect:"))
        previous_work = work_size()
        access = access_factory(source, entry, hosts, rules, clock=clock, save=save_checkpoint)
        previous = entry.get("head_sha") if kind in ("git", "package-index") else entry.get("index_sha256")
        row = dict(id=sid, previous_sha=previous, current_sha=None, status="UNVERIFIED",
                   changed_path_count=0, candidates=[], **{k: source[k] for k in
                   ("url", "repo", "branch", "role", "source_group") if k in source})
        try:
            if kind == "editorial-content":
                answer = (reviewed or {}).get(sid)
                if answer is not None:
                    if not isinstance(answer, dict):
                        raise ValueError("Expected a supplemental content review object: " + sid)
                    row.update(current_sha=answer.get("current_sha"), status="CONTENT_INVENTORY_SUBMITTED")
                elif source.get("browser_only"):
                    row["status"] = "CONTENT_INVENTORY_PENDING"
                    return row
                elif rules.get("editorial_discovery"):
                    prior_index = (entry.get("last_discovery") or {}).get("current_sha")
                    signal = editorial_signal(source, access)
                    row.update(status="EDITORIAL_INDEX_ONLY", snapshot=signal,
                               discovery_sha256=signal["sha256"])
                    row["candidates"] = [
                        {"path": path, "title": title}
                        for path, title in signal["links"].items()
                        if (entry.get("last_discovery") or {}).get("snapshot", {})
                           .get("links", {}).get(path) != title
                    ]
                    row["changed_path_count"] = len(row["candidates"])
                    row["index_unchanged"] = prior_index == signal["sha256"]
                else:
                    row["status"] = "CONTENT_INVENTORY_PENDING"
                    return row
            elif kind in ("http-index", "site-index", "rss-forum"):
                if kind == "http-index":
                    from satdigitalne_source_watch import scan_source
                elif kind == "site-index":
                    from gioppygio_source_watch import scan_source
                else:
                    from linuxsat_source_watch import scan_source
                row.update(scan_source(source, entry, access=access))
            else:
                def fetch_current():
                    args = (source["repo"], source["branch"])
                    return fetch_head(*args, access=access) if fetch_head is branch_head else fetch_head(*args)
                current = access.snapshot("head", fetch_current)
                row["current_sha"] = current
                if current == previous:
                    row["status"] = "UNCHANGED_SKIP"
                elif kind == "package-index":
                    def read(repo, rev):
                        if fetch_package_index is not read_package_index:
                            return fetch_package_index(repo, rev)
                        return access.snapshot("packages:" + rev, lambda:
                            read_package_index(repo, rev, access).decode("utf-8")).encode()
                    row.update(compare_package_indices(source["repo"], previous, current, read))
                else:
                    args = (source["repo"], previous, current)
                    result = (fetch_compare(*args, access=access) if fetch_compare is compare else fetch_compare(*args))
                    files = result["files"]
                    if result.get("status") != "ahead" or result.get("ahead_by", 0) < 1:
                        row["status"] = "DIVERGED_REVIEW_NO_ADVANCE"
                    elif len(files) >= 300 or result.get("total_commits", 0) >= 250:
                        row["status"] = "COMPARISON_TRUNCATED_REVIEW_NO_ADVANCE"
                    else:
                        changed = [{"path": f["filename"], "status": f.get("status")}
                                   for f in files if candidate(f["filename"], source)]
                        row.update(status="CHANGED_REVIEW_REQUIRED" if changed else "UNRELATED_CHANGES_ONLY",
                                   candidates=changed[:100], changed_path_count=len(changed),
                                   candidate_list_truncated=len(changed) > 100)
            if kind == "editorial-content":
                entry["discovery_pending"] = merge_editorial_pending(
                    entry.get("discovery_pending", []), row["candidates"],
                    entry.get("discovery_dispositions", []))
            else:
                entry["discovery_pending"] = row["candidates"]
            entry.pop("request_resume", None)
            entry.pop("in_progress", None)
            if "snapshot" in row:
                entry["last_discovery"] = {"current_sha": row.get("discovery_sha256", row["current_sha"]),
                                           "status": row["status"], "snapshot": row["snapshot"]}
                if "html_sha256" in row:
                    entry["last_discovery"]["html_sha256"] = row["html_sha256"]
            if (row["status"] not in INCOMPLETE_COMPARISONS
                    and not (kind == "editorial-content" and
                             ((reviewed or {}).get(sid) or {}).get("result") == "BLOCKED")):
                entry["last_successful_scan"] = datetime.fromtimestamp(clock(), timezone.utc).isoformat()
        except Deferred as exc:
            added = max(0, work_size() - previous_work)
            row.update(status=str(exc), not_before=exc.not_before, deferred_at=clock(),
                       checkpoints_added=added,
                       access_gate_only=getattr(exc, "access_gate_only", False))
            if exc.request is not None:
                row["deferred_request"] = exc.request
            if exc.http_status is not None:
                row["http_status"] = exc.http_status
        except (ValueError, KeyError, urllib.error.HTTPError, urllib.error.URLError,
                OSError, RuntimeError, http.client.HTTPException) as exc:
            row.update(status="SOURCE_ERROR_NO_ADVANCE", error=str(exc)[:250])
        for key in ("content_resume_cursor", "request_resume"):
            if key in entry:
                row[key] = entry[key]
        return row

    sources = active_sources(config, reviewed)
    plan_sha = fingerprint({"sources": sources, "policy": rules, "reviewed": reviewed or {}})
    report["scan_plan_sha256"] = plan_sha
    if resume_report is None:
        rows = {source["id"]: scan_one(source) for source in sources}
        revisit_deferred(sources, rows, scan_one, clock, queue_sleep)
    else:
        if (resume_report.get("scan_plan_sha256") != plan_sha
                or resume_report.get("status") != report["status"]):
            raise ValueError("Resume requires the previous report from the same source plan")
        previous_rows = resume_report["sources"]
        if [row["id"] for row in previous_rows] != [source["id"] for source in sources]:
            raise ValueError("Resume report does not match the ordered registered sources")
        rows = {row["id"]: dict(row) for row in previous_rows}
        for source in sources:
            sid, kind = source["id"], source["kind"]
            entry = state["sources"][sid]
            row = rows[sid]
            baseline = entry.get("head_sha" if kind in ("git", "package-index") else "index_sha256")
            if row["previous_sha"] != baseline:
                raise ValueError("Source baseline changed since the saved report: " + sid)
            # Other work in the same cycle may have moved the content cursor.
            if "content_resume_cursor" in entry:
                row["content_resume_cursor"] = entry["content_resume_cursor"]
            else:
                row.pop("content_resume_cursor", None)
        revisit_deferred(sources, rows, scan_one, clock, queue_sleep, idle_seconds=0)
    report["sources"] = [rows[source["id"]] for source in sources]
    report["deferred_queue"] = [
        {key: row[key] for key in ("id", "status", "not_before", "defer_reason",
                                  "deferred_request", "checkpoints_added") if key in row}
        for row in report["sources"] if row["status"] in DEFERRED_STATUSES
    ]
    report["changed_sources"] = sum(r["status"] in ("CHANGED_REVIEW_REQUIRED", "INITIAL_BASELINE_REVIEW_REQUIRED")
                                    for r in report["sources"])
    report["unchanged_sources"] = sum(r["status"] == "UNCHANGED_SKIP" for r in report["sources"])
    report["targeted_sources_not_requested"] = [
        s["id"] for s in supplemental_sources(config)
        if s["cadence"] == "targeted" and s["id"] not in (reviewed or {})
    ]
    annotate_coverage(config, state, report, reviewed)
    for row in report["sources"]:
        entry = state["sources"][row["id"]]
        if config.get("scan_engine") or row["id"] in (reviewed or {}) or "last_successful_scan" in entry or "access" in entry:
            entry["last_result"] = row["coverage_status"]
    save_checkpoint()
    return report


def write_checkpoint(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as fh:
        staging = Path(fh.name)
        try:
            json.dump(state, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
            os.replace(staging, path)
        finally:
            staging.unlink(missing_ok=True)


CONTENT_ID = re.compile(r"[A-Za-z0-9_.:/-]{1,180}")
DIGEST = re.compile(r"[a-f0-9]{64}")


def content_target(source, cursor):
    url = cursor["url"]
    host = https_host(url)
    parsed = urllib.parse.urlsplit(url)
    if source.get("browser_only") and source["id"] == "ihad-picons-forum":
        if (host != "i-have-a-dreambox.com" or parsed.path != "/forum/index.php" or parsed.fragment
                or not re.fullmatch(r"(?:board/357-picons-skin|thread/[1-9][0-9]*[A-Za-z0-9_%.-]*)/(?:&pageNo=[1-9][0-9]*)?", parsed.query)):
            raise ValueError("Untrusted IHAD forum content target")
    elif parsed.fragment or parsed.query and not re.fullmatch(r"pageNo=[1-9][0-9]*", parsed.query):
        raise ValueError("Content cursor must not contain credentials or tracking parameters")
    if source["kind"] == "rss-forum":
        from linuxsat_source_watch import HOSTS
        if host not in HOSTS or not re.match(
                r"^/(?:thread/[1-9][0-9]*(?:[-/]|$)|board/19(?:[-/]|$)|"
                r"cms/file-download/[1-9][0-9]*/?$|attachment/[1-9][0-9]*(?:[-/]|$))", parsed.path):
            raise ValueError("Untrusted LinuxSat content target")
    elif host != https_host(source["url"]):
        raise ValueError("Content target must match its registered source host")
    for field in ("board_page", "thread_id", "thread_page", "post_id", "attachment_id"):
        if field in cursor and cursor[field] is not None and (
                type(cursor[field]) is not int or cursor[field] < 1):
            raise ValueError("Invalid content cursor field: " + field)
    return url


def content_record(config, state, source_id, *, progress=None, permit=None, clock=time.time):
    known = {x["id"]: x for x in config["sources"] + supplemental_sources(config)}
    src, entry = known[source_id], state["sources"][source_id]
    common = state.setdefault("scan_engine", {})
    access = Access(src, entry, common.setdefault("hosts", {}), config.get("scan_engine"), clock=clock)
    if progress is None and permit is None:
        return {"source": source_id, "cursor": entry.get("content_resume_cursor"),
                "initial_audit": {k: v for k, v in entry.get("initial_audit", {}).items()
                                  if k not in ("evidence", "threads_first_page_read")},
                "access": entry.get("access", {}),
                "partial_content_evidence": entry.get("partial_content_evidence"),
                "not_before": access.deadline(https_host(src["url"])),
                "candidates": entry.get("discovery_pending", []),
                "complete_checkpoint": entry.get("content_checkpoint"),
                "last_result": entry.get("last_result")}
    ledger = entry.setdefault("verified_content", {})
    digests = common.setdefault("verified_sha256", {})
    if permit is not None:
        url = content_target(src, permit["cursor"])
        key, digest = permit.get("id"), permit.get("sha256")
        if ((key and not permit.get("mutable") and key in ledger
             and (digest is None or ledger[key]["sha256"] == digest)) or
                (digest and digest in digests and permit.get("same_artifact") is True)):
            return {"status": "SKIP_KNOWN_BYTES", "url": url,
                    "identity_review_separate": True}
        access.before(url, wait=False)
        return {"status": "READY", "url": url, "interval": access.state.get("interval", access.base)}
    if src.get("browser_only") and progress.get("via") != "cloud-browser":
        raise ValueError("IHAD content observations require the authorized Cloud Browser session")
    if src["kind"] == "rss-forum" and progress.get("via") != "cloud-browser":
        raise ValueError("LinuxSat content observations require the existing guest Cloud Browser")
    cursor = progress["cursor"]
    url = content_target(src, cursor)
    observed = progress.get("observed_url") or url
    content_target(src, {"url": observed})
    status = progress.get("http_status")
    if type(status) is not int or not 100 <= status <= 599:
        raise ValueError("Invalid observed HTTP status")
    elapsed = progress.get("elapsed_seconds", 0)
    if not valid_interval(elapsed):
        raise ValueError("Invalid observed duration")
    retry = progress.get("retry_after")
    if retry is not None and (not isinstance(retry, (str, int)) or len(str(retry)) > 80):
        raise ValueError("Invalid Retry-After observation")
    receipts = progress.get("verified", [])
    if not isinstance(receipts, list) or len(receipts) > 400:
        raise ValueError("Invalid verified evidence list")
    if receipts and not 200 <= status < 300:
        raise ValueError("A failed response cannot verify new content")
    pending = []
    for item in receipts:
        key, sha = item["id"], item["sha256"]
        if not CONTENT_ID.fullmatch(key) or not DIGEST.fullmatch(sha):
            raise ValueError("Expected stable evidence ID and SHA-256")
        if item.get("kind") not in {"post", "attachment", "reference", "logo", "article", "index"}:
            raise ValueError("Unsupported evidence kind")
        proof_url = content_target(src, {"url": item["url"]})
        rec = {"sha256": sha, "kind": item["kind"], "url": proof_url}
        if "bytes" in item:
            if type(item["bytes"]) is not int or item["bytes"] <= 0:
                raise ValueError("Invalid evidence byte count")
            rec["bytes"] = item["bytes"]
        if key in ledger and ledger[key]["sha256"] != sha:
            history = ledger[key].get("previous", []) + [
                {k: v for k, v in ledger[key].items() if k != "previous"}]
            rec["previous"] = history
        pending.append((key, rec))
    disposition = editorial_disposition(entry, src, progress, url, observed, status, pending, clock)
    if disposition is not None:
        entry["discovery_pending"], entry["discovery_dispositions"] = disposition
    entry["content_resume_cursor"] = cursor
    for key, rec in pending:
        ledger[key] = rec
        origin = source_id + ":" + key
        locations = digests.setdefault(rec["sha256"], [])
        if origin not in locations:
            locations.append(origin)
    entry["last_result"] = "REVIEW" if 200 <= status < 300 else "BLOCKED"
    access.observe(observed, status, elapsed, {"Retry-After": retry}, save=False)
    return {"status": entry["last_result"], "cursor": cursor,
            "verified_receipts": len(pending), "complete": False,
            **({"discovery_disposition": disposition[1][-1]["decision"]}
               if disposition is not None else {})}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--state", type=Path, default=STATE)
    parser.add_argument("--output", type=Path, help="Write one JSON report (otherwise stdout)")
    parser.add_argument("--validate-only", action="store_true")
    parser.add_argument("--content-review", type=Path,
                        help="JSON reviews keyed by source ID and bound to the exact observed revisions")
    parser.add_argument("--advance", action="store_true",
                        help="Explicitly acknowledge reviewed source changes; not an automatic publication")
    parser.add_argument("--persist-state", action="store_true",
                        help="Durably checkpoint pace, discovery and progress without claiming completion")
    parser.add_argument("--resume-due", type=Path, metavar="REPORT",
                        help="Revisit only due deferrals from this cycle's saved report, without waiting")
    extra = parser.add_mutually_exclusive_group()
    extra.add_argument("--content-plan", metavar="SOURCE")
    extra.add_argument("--permit-content", type=Path, metavar="REQUEST")
    extra.add_argument("--record-content", type=Path, metavar="OBSERVATION")
    extra.add_argument("--linuxsat-progress", dest="linuxsat_progress", type=Path, metavar="OBSERVATION",
                       help="Legacy guest-browser receipt, handled by the same shared content interface")
    args = parser.parse_args()
    auxiliary = args.content_plan or args.permit_content or args.record_content or args.linuxsat_progress
    if auxiliary and (args.advance or args.validate_only or args.content_review or args.output or args.resume_due):
        parser.error("Choose either content coordination or a source cycle")
    if args.resume_due and (args.advance or args.validate_only or not args.persist_state):
        parser.error("--resume-due requires --persist-state and does not advance baselines")
    config, state = read_json(args.config), read_json(args.state)
    validate(config, state)
    if auxiliary:
        saving = args.record_content or args.linuxsat_progress
        doc = read_json(saving or args.permit_content) if not args.content_plan else None
        if args.linuxsat_progress:
            doc.update(source_id=LINUXSAT_ID, via="cloud-browser")
        try:
            if args.content_plan:
                result = content_record(config, state, args.content_plan)
            else:
                result = content_record(config, state, doc["source_id"],
                                        progress=doc if saving else None,
                                        permit=doc if args.permit_content else None)
        except Deferred as exc:
            if saving:
                write_checkpoint(args.state, state)
            print(json.dumps({"status": str(exc), "not_before": exc.not_before}))
            return 2
        if saving:
            write_checkpoint(args.state, state)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.validate_only:
        print(f"VALID_CONFIG: {len(config['sources'])} core sources and "
              f"{len(supplemental_sources(config))} supplemental sources; no content scan")
        return 0
    def persist():
        if args.persist_state:
            write_checkpoint(args.state, state)
    result = scan(config, state, reviewed=read_json(args.content_review) if args.content_review else None,
                  save_checkpoint=persist,
                  resume_report=read_json(args.resume_due) if args.resume_due else None)
    payload = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    if args.output:
        # Replace atomically, so resuming into the same report path is safe.
        write_checkpoint(args.output, result)
    else:
        print(payload, end="")
    if args.advance:
        if not result["safe_to_advance_after_explicit_review"]:
            print("BLOCKED: content coverage is incomplete; no complete checkpoint was advanced", file=sys.stderr)
            return 2
        changed = [r for r in result["sources"] if r["coverage_status"] == "PASS"]
        if changed:
            by_id = {s["id"]: s for s in active_sources(config, {r["id"]: {} for r in changed})}
            for row in changed:
                kind = by_id[row["id"]]["kind"]
                entry = state["sources"][row["id"]]
                if kind == "rss-forum":
                    entry["content_checkpoint"] = row["content_review"]
                    if row["content_review"].get("initial_audit_complete") is True:
                        entry.setdefault("initial_audit", {})["status"] = "COMPLETE"
                        entry.pop("content_resume_cursor", None)
                if kind in ("http-index", "site-index", "rss-forum") and row["current_sha"] and row.get("snapshot") is not None:
                    state["sources"][row["id"]]["index_sha256"] = row["current_sha"]
                    state["sources"][row["id"]]["snapshot"] = row["snapshot"]
                elif kind == "editorial-content":
                    entry["index_sha256"] = row["current_sha"]
                elif kind in ("git", "package-index"):
                    state["sources"][row["id"]]["head_sha"] = row["current_sha"]
                state["sources"][row["id"]]["content_review"] = row["content_review"]
            write_checkpoint(args.state, state)
            print("ACKNOWLEDGED: " + str(len(changed)) + " source checkpoint(s); no picons published", file=sys.stderr)
    return 0 if result["safe_to_advance_after_explicit_review"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
