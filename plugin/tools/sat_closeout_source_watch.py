#!/usr/bin/env python3
"""Read-only closeout guard for the SAT source-watch cycle; never fetches content."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit

from sat_source_watch import CONFIG, STATE, read_json

BLOCKERS = {"HOST_UNAVAILABLE", "SERVER_LIMIT", "BROWSER_UNAVAILABLE",
            "PERMISSION_DENIED", "BINARY_TRANSFER_UNAVAILABLE", "PLATFORM_DEADLINE",
            "IDENTITY_UNCONFIRMED", "SOURCE_ERROR"}
INTERVAL_REASONS = {"server_window_pending", "internal_wait_budget_exhausted"}
FORUM = "linuxsat-e2-picons-forum"


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("Expected timezone-aware UTC timestamp")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.utcoffset() is None:
        raise ValueError("Expected timezone-aware UTC timestamp")
    return parsed.timestamp()


def candidate_identity(item):
    # The scanner's observations may add or remove a reason without changing the work.
    for field in ("thread_id", "path", "bundle", "filename", "url"):
        if isinstance(item.get(field), str) and item[field]:
            return field, item[field]
    return "row", digest(item)


def locator(source, item):
    origin = urlsplit(source.get("url") or "")
    item_url = item.get("url")
    if item_url:
        target = urlsplit(item_url)
        if (target.scheme == "https" and target.hostname == origin.hostname
                and not (target.username or target.password)):
            return target.path
    return next((item[k] for k in ("path", "filename", "thread_id")
                 if isinstance(item.get(k), str)), None)


def closeout(config, state, report, *, run_start, now, evidence=None):
    if report.get("status") != "READ_ONLY_SOURCE_COMPARISON":
        raise ValueError("Expected report from SAT source-watch")
    if run_start > now:
        raise ValueError("Run start is in the future")
    evidence = {} if evidence is None else evidence
    if not isinstance(evidence, dict):
        raise ValueError("Stop evidence must be keyed by source id")
    rows = {r["id"]: r for r in report["sources"]}
    specs = {s["id"]: s for s in config["sources"] + config.get("supplemental_sources", [])}
    active = {s["id"] for s in config["sources"]}
    active |= {s["id"] for s in config.get("supplemental_sources", [])
               if s["cadence"] == "each-cycle"}
    if (len(rows) != len(report["sources"]) or not active <= rows.keys()
            or rows.keys() - specs.keys() or evidence.keys() - specs.keys()):
        raise ValueError("Report/evidence does not match registered SAT sources")
    deferred_rows = report.get("deferred_queue")
    if not isinstance(deferred_rows, list):
        raise ValueError("Report has no current engine deferred_queue")
    deferred = {r["id"]: r for r in deferred_rows}
    if len(deferred) != len(deferred_rows) or deferred.keys() - rows.keys():
        raise ValueError("Invalid deferred queue source ids")

    pending = []
    for sid, spec in specs.items():
        current = rows.get(sid, {})
        persisted = state["sources"][sid]
        pool = {}
        records = persisted.get("discovery_pending", [])
        if spec["kind"] != "editorial-content" or "discovery_pending" not in persisted:
            records = [*records, *current.get("candidates", [])]
        for record in records:
            pool[candidate_identity(record)] = record
        items = []
        for identity, record in sorted(pool.items()):
            # A report consumer must use the existing adapter and its URL/TLS gate.
            items.append({"id": digest(identity), "locator": locator(spec, record)})
        prior_audit = persisted.get("initial_audit", {})
        cursor = persisted.get("content_resume_cursor")
        unfinished_forum = sid == FORUM and prior_audit.get("status") != "COMPLETE"
        # Every registered source keeps its own exact content continuation.
        # Only LinuxSat's unfinished initial audit requires a missing-cursor marker.
        if unfinished_forum and not cursor:
            cursor = {"status": "EXACT_CURSOR_REQUIRED"}
        row_coverage = current.get("coverage_status")
        d = deferred.get(sid)
        # A failed wire request with nothing already queued is just a deferral.
        unresolved = sid in rows and row_coverage not in ("PASS", "SKIP") and not d
        if not (items or cursor or unresolved or d):
            continue
        scope_key = digest({"items": [x["id"] for x in items], "cursor": cursor,
                            "previous": current.get("previous_sha"),
                            "current": current.get("current_sha"),
                            "deferred": d})
        proof = evidence.get(sid, {})
        if not isinstance(proof, dict):
            raise ValueError("Expected a stop evidence object for " + sid)
        stop = proof.get("stop")
        # Historical audit metadata is not a reason to stop content work.
        if isinstance(stop, dict) and stop.get("result") == "RIGHTS_UNCONFIRMED":
            stop = None
        reviewed = proof.get("reviewed", [])
        if not isinstance(reviewed, list):
            raise ValueError("Expected a reviewed items list for " + sid)

        def valid_marker(mark):
            return (isinstance(mark, dict)
                    and all(isinstance(mark.get(x), str) and mark[x].strip()
                            for x in ("at", "step", "result"))
                    and run_start <= timestamp(mark["at"]) <= now)

        exact_ids = {x["id"] for x in items}
        handled = set()
        for mark in reviewed:
            if not valid_marker(mark) or mark.get("item_id") not in exact_ids:
                raise ValueError("Stale or unknown content receipt for " + sid)
            if mark.get("result") not in ("CONTENT_COMPARED", "CONTENT_EXCLUDED"):
                raise ValueError("Metadata/index checks do not resolve content for " + sid)
            handled.add(mark["item_id"])
        unhandled = [x for x in items if x["id"] not in handled]
        block = None
        if stop is not None:
            if (not valid_marker(stop) or stop.get("scope_sha256") != scope_key
                    or stop.get("result") not in BLOCKERS
                    or not isinstance(stop.get("detail"), str) or not stop["detail"].strip()):
                raise ValueError("Missing or stale exact stop evidence for " + sid)
            block = stop
        elif (d and d.get("defer_reason") in INTERVAL_REASONS
              and type(d.get("not_before")) in (int, float) and d["not_before"] > now):
            block = {"result": "REQUEST_DEFERRED", "not_before": d["not_before"]}

        has_content = bool(unhandled or cursor or unresolved)
        if not (has_content or d):
            continue
        # A transport cooldown does not block already queued contents on its own.
        # Unclear identity can stop a reviewed candidate, never unvisited content.
        stopped_for_identity = block and block["result"] == "IDENTITY_UNCONFIRMED"
        content_stopped = bool(block and block["result"] != "REQUEST_DEFERRED"
                               and (not stopped_for_identity or (items and not unhandled and not cursor)))
        request_due = bool(d and (type(d.get("not_before")) not in (int, float)
                                    or d["not_before"] <= now)
                           and d.get("defer_reason") not in
                           ("resume_budget_exhausted", "server_retry_budget_exhausted"))
        request_stopped = bool(block and not stopped_for_identity)
        actionable = ((has_content and not content_stopped)
                      or (request_due and not request_stopped) or not block)
        pending.append({"id": sid, "kind": spec["kind"],
                        "cadence": spec.get("cadence", "each-cycle"),
                        "coverage_status": row_coverage,
                        "state": "ACTION_REQUIRED" if actionable else "BLOCKED",
                        "scope_sha256": scope_key, "queued_items": len(items),
                        "unreviewed_items": unhandled, "required_cursor": cursor,
                        "deferred_request": d, "request_due": request_due, "stop": block})

    actionable = sum(x["state"] == "ACTION_REQUIRED" for x in pending)
    status = ("ACTION_REQUIRED" if actionable else "INCOMPLETE_BLOCKED"
              if pending or report.get("complete_content_cycle") is not True else "COMPLETE")
    return {
        "status": status, "actionable_sources": actionable,
        "blocked_sources": len(pending) - actionable,
        "request_deferrals": len(deferred), "pending_sources": pending,
        "queued_items": sum(x["queued_items"] for x in pending),
        "editorial_queued_items": sum(x["queued_items"] for x in pending
                                      if x["kind"] == "editorial-content"),
        "editorial_queued_sources": sum(x["queued_items"] > 0 for x in pending
                                        if x["kind"] == "editorial-content"),
        "no_picon_publication": True, "no_ipk_build": True,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--state", type=Path, default=STATE)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--run-start", required=True, help="Actual cycle start in ISO 8601 UTC")
    parser.add_argument("--stop-evidence", type=Path)
    try:
        args = parser.parse_args()
        result = closeout(read_json(args.config), read_json(args.state), read_json(args.report),
                          run_start=timestamp(args.run_start), now=datetime.now(timezone.utc).timestamp(),
                          evidence=read_json(args.stop_evidence) if args.stop_evidence else None)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print("Invalid SAT closeout input: " + str(exc), file=sys.stderr)
        return 4
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return {"COMPLETE": 0, "INCOMPLETE_BLOCKED": 2, "ACTION_REQUIRED": 3}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
