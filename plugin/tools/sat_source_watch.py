#!/usr/bin/env python3
"""Change-only, read-only upstream picon source watcher for one Warder SAT cycle.

Never downloads package binaries, alters artwork, or publishes production archives.
An --advance requires separately reviewed candidates and explicit execution.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "reports/sat-manager/sources.json"
STATE = ROOT / "reports/sat-manager/source-watch-state.json"
LINUXSAT_ID = "linuxsat-e2-picons-forum"
SHA = re.compile(r"^[0-9a-f]{40}$")
REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
CANDIDATE_EXT = {".png", ".svg", ".tv", ".radio", ".xml", ".csv", ".json", ".txt"}


def read_json(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("Expected object: " + str(path))
    return value


def write_checkpoint(path: Path, state: dict) -> None:
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix="." + path.name + "-", delete=False) as out:
            temp = Path(out.name)
            json.dump(state, out, indent=2, ensure_ascii=False)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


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
    if not isinstance(sources, list) or len(sources) != 10:
        raise ValueError("Expected ten curated sources")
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
            minimum = item.get("server_min_interval_seconds", 0)
            if type(minimum) not in (int, float) or not 0 <= minimum < float("inf"):
                raise ValueError("Invalid LinuxSat published server minimum")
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


def api(path: str) -> dict:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "Warder-SAT-Picon-Source-Watch/1.0",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request("https://api.github.com" + path, headers=headers)
    with urllib.request.urlopen(req, timeout=35) as response:
        raw = response.read(4_000_001)
    if len(raw) > 4_000_000:
        raise RuntimeError("Too large GitHub API response; review manually")
    return json.loads(raw)


def branch_head(repo: str, branch: str) -> str:
    b = urllib.parse.quote(branch, safe="")
    response = api("/repos/" + repo + "/branches/" + b)
    head = response["commit"]["sha"]
    if not SHA.fullmatch(head):
        raise ValueError("Invalid source head SHA")
    return head


def compare(repo: str, old: str, new: str) -> dict:
    return api("/repos/" + repo + "/compare/" + old + "..." + new + "?per_page=100")


def read_package_index(repo: str, revision: str) -> bytes:
    if repo != "oe-alliance/picons-feed" or not SHA.fullmatch(revision):
        raise ValueError("Untrusted package index identity")
    url = f"https://raw.githubusercontent.com/{repo}/{revision}/Packages"
    req = urllib.request.Request(url, headers={"Accept": "text/plain", "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=35) as response:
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
            if answer is None:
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
        elif kind == "rss-forum" and row["status"].startswith("LINUXSAT_"):
            result, reason = "BLOCKED", "Forum request deferred; resume from the recorded cursor"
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
        elif (kind in ("git", "package-index")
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


def scan_linuxsat(source, entry, save_checkpoint, make_policy=None):
    from linuxsat_source_watch import AccessPolicy, LinuxSatDeferred, scan_source

    access = entry.setdefault("access", {})
    policy = (make_policy or AccessPolicy)(access, source.get("server_min_interval_seconds", 0))
    try:
        # Preserve evidence immediately, including when a later source fails.
        row = scan_source(source, entry, policy=policy)
    except LinuxSatDeferred as exc:
        row = {"id": source["id"], "url": source["url"], "status": exc.status,
               "previous_sha": entry.get("index_sha256"), "current_sha": None,
               "candidates": [], "changed_path_count": 0}
        if exc.status == "LINUXSAT_SERVER_INTERVAL":
            row["not_before"] = access["last_finished"] + policy.minimum
        elif access.get("not_before"):
            row["not_before"] = access["not_before"]
        row["retry_this_cycle"] = exc.retry_this_run
    finally:
        save_checkpoint()
    if entry.get("content_resume_cursor"):
        row["content_resume_cursor"] = entry["content_resume_cursor"]
    if entry.get("partial_content_evidence"):
        row["partial_content_evidence"] = entry["partial_content_evidence"]
    return row


def scan(config: dict, state: dict, fetch_head=branch_head, fetch_compare=compare,
         fetch_package_index=read_package_index, reviewed=None, *, save_checkpoint=lambda: None,
         linuxsat_policy=None) -> dict:
    report = {
        "schema": 1,
        "manager": "Warder SAT Picon Manager",
        "status": "READ_ONLY_SOURCE_COMPARISON",
        "no_picon_publication": True,
        "no_ipk_build": True,
        "sources": [],
    }
    for source in active_sources(config, reviewed):
        sid = source["id"]
        if source["kind"] == "editorial-content":
            answer = (reviewed or {}).get(sid)
            if answer is not None and not isinstance(answer, dict):
                raise ValueError("Expected a supplemental content review object: " + sid)
            report["sources"].append({
                "id": sid, "url": source["url"], "role": source["role"],
                "previous_sha": state["sources"][sid].get("index_sha256"),
                "current_sha": answer.get("current_sha") if answer else None,
                "status": "CONTENT_INVENTORY_SUBMITTED" if answer else "CONTENT_INVENTORY_PENDING",
                "candidates": [], "changed_path_count": 0,
            })
            continue
        if source["kind"] in ("http-index", "site-index", "rss-forum"):
            if source["kind"] == "http-index":
                from satdigitalne_source_watch import scan_source
            elif source["kind"] == "site-index":
                from gioppygio_source_watch import scan_source
            try:
                if source["kind"] == "rss-forum":
                    row = scan_linuxsat(source, state["sources"][sid], save_checkpoint, linuxsat_policy)
                else:
                    row = scan_source(source, state["sources"][sid])
            except (ValueError, KeyError, urllib.error.HTTPError, urllib.error.URLError,
                    TimeoutError, OSError, RuntimeError) as exc:
                row = {
                    "id": sid, "url": source["url"], "previous_sha": state["sources"][sid].get("index_sha256"),
                    "current_sha": None, "status": "SOURCE_ERROR_NO_ADVANCE",
                    "error": str(exc)[:250], "candidates": [], "changed_path_count": 0,
                }
                if source["kind"] == "rss-forum":
                    entry = state["sources"][sid]
                    for key in ("content_resume_cursor", "partial_content_evidence"):
                        if key in entry:
                            row[key] = entry[key]
            report["sources"].append(row)
            continue
        previous = state["sources"][sid]["head_sha"]
        row = {
            "id": sid, "repo": source["repo"], "branch": source["branch"],
            "role": source["role"], "source_group": source["source_group"],
            "previous_sha": previous, "current_sha": None,
            "status": "UNVERIFIED", "changed_path_count": 0, "candidates": [],
        }
        try:
            current = fetch_head(source["repo"], source["branch"])
            row["current_sha"] = current
            if current == previous:
                row["status"] = "UNCHANGED_SKIP"
            elif source["kind"] == "package-index":
                row.update(compare_package_indices(source["repo"], previous, current, fetch_package_index))
            else:
                result = fetch_compare(source["repo"], previous, current)
                files = result["files"]
                ahead = result.get("ahead_by", 0)
                if result.get("status") != "ahead" or ahead < 1:
                    row["status"] = "DIVERGED_REVIEW_NO_ADVANCE"
                elif len(files) >= 300 or result.get("total_commits", 0) >= 250:
                    row["status"] = "COMPARISON_TRUNCATED_REVIEW_NO_ADVANCE"
                else:
                    changed = [
                        {"path": f["filename"], "status": f.get("status")}
                        for f in files if candidate(f["filename"], source)
                    ]
                    row["status"] = "CHANGED_REVIEW_REQUIRED" if changed else "UNRELATED_CHANGES_ONLY"
                    row["changed_path_count"] = len(changed)
                    row["candidates"] = changed[:100]
                    row["candidate_list_truncated"] = len(changed) > 100
        except (ValueError, KeyError, urllib.error.HTTPError, urllib.error.URLError, OSError, RuntimeError) as exc:
            row["status"] = "SOURCE_ERROR_NO_ADVANCE"
            row["error"] = str(exc)[:250]
        report["sources"].append(row)
    report["changed_sources"] = sum(r["status"] in ("CHANGED_REVIEW_REQUIRED", "INITIAL_BASELINE_REVIEW_REQUIRED") for r in report["sources"])
    report["unchanged_sources"] = sum(r["status"] == "UNCHANGED_SKIP" for r in report["sources"])
    report["targeted_sources_not_requested"] = [
        s["id"] for s in supplemental_sources(config)
        if s["cadence"] == "targeted" and s["id"] not in (reviewed or {})
    ]
    return annotate_coverage(config, state, report, reviewed)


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
    parser.add_argument("--linuxsat-progress", type=Path,
                        help="Record a guest browser observation and its next unreviewed cursor; no network")
    args = parser.parse_args()
    if args.linuxsat_progress and (args.advance or args.validate_only or args.content_review or args.output):
        parser.error("--linuxsat-progress is standalone; it does not scan or advance baselines")
    config, state = read_json(args.config), read_json(args.state)
    validate(config, state)
    if args.validate_only:
        print(f"VALID_CONFIG: {len(config['sources'])} core sources and "
              f"{len(supplemental_sources(config))} supplemental sources; no content scan")
        return 0
    if args.linuxsat_progress:
        from linuxsat_source_watch import AccessPolicy, LinuxSatDeferred, record_content_progress

        entry = state["sources"][LINUXSAT_ID]
        policy = AccessPolicy(entry.setdefault("access", {}))
        progress = read_json(args.linuxsat_progress)
        try:
            record_content_progress(entry, progress, policy)
        except LinuxSatDeferred as exc:
            write_checkpoint(args.state, state)
            print(exc.status)
            return 2
        write_checkpoint(args.state, state)
        return 0
    before = json.dumps(state["sources"][LINUXSAT_ID], sort_keys=True)

    def save_linuxsat():
        nonlocal before
        current = json.dumps(state["sources"][LINUXSAT_ID], sort_keys=True)
        if current != before:
            write_checkpoint(args.state, state)
            before = current

    result = scan(config, state, reviewed=read_json(args.content_review) if args.content_review else None,
                  save_checkpoint=save_linuxsat)
    payload = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(payload, encoding="utf-8")
    else:
        print(payload, end="")
    if args.advance:
        if not result["safe_to_advance_after_explicit_review"]:
            print("BLOCKED: content coverage is incomplete; no checkpoint was changed", file=sys.stderr)
            return 2
        changed = [r for r in result["sources"] if r["coverage_status"] == "PASS"]
        if changed:
            by_id = {s["id"]: s for s in active_sources(config, {r["id"]: {} for r in changed})}
            for row in changed:
                kind = by_id[row["id"]]["kind"]
                entry = state["sources"][row["id"]]
                if kind == "rss-forum":
                    entry["content_checkpoint"] = row["content_review"]
                    entry.pop("content_resume_cursor", None)
                if kind in ("http-index", "site-index", "rss-forum") and row["current_sha"]:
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
