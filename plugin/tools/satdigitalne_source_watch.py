#!/usr/bin/env python3
"""Read-only catalogue comparison for 005jon / SatDigitalne SAT picons.

Checks the HTML index and transparent SRP archive validators. When validators
are missing, hashes a bounded full HTTPS response without storing the archive.
"""
from __future__ import annotations

import hashlib
import http.client
import zlib
from html.parser import HTMLParser
import json
import re
import urllib.error
import urllib.parse
import urllib.request

CATALOG_URL = "https://feed.satdigitalne.cz/picon/"
MAX_HTML = 1024 * 1024
MAX_HEAD = 32
MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_CYCLE_BYTES = 512 * 1024 * 1024
ALLOWED_HOST = "feed.satdigitalne.cz"
FILENAME_RE = re.compile(r"^srp\.[A-Za-z0-9._-]{10,190}\.tar\.xz$")
REQUIRED_GEOMETRIES = (
    "220x132-220x132.light.on.transparent",
    "400x240-400x240.light.on.transparent",
)
USER_AGENT = "Warder-SAT-Source-Watch/1.0 (read-only)"


class Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.files = set()

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        target = dict(attrs).get("href", "")
        address = urllib.parse.urljoin(CATALOG_URL, target)
        parsed = urllib.parse.urlsplit(address)
        if (parsed.scheme != "https" or parsed.hostname != ALLOWED_HOST
                or parsed.path.count("/") != 2 or not parsed.path.startswith("/picon/")
                or parsed.query or parsed.fragment):
            return
        name = urllib.parse.unquote(parsed.path.rsplit("/", 1)[-1])
        if FILENAME_RE.fullmatch(name):
            self.files.add(name)


def catalog_names(document: bytes) -> list[str]:
    if not document or len(document) > MAX_HTML:
        raise ValueError("Catalogue HTML size outside safety limit")
    parser = Links()
    parser.feed(document.decode("utf-8", errors="replace"))
    names = sorted(parser.files)
    if len(names) < 12:
        raise ValueError("Suspiciously small SAT SRP listing; do not advance")
    return names


def requested_archives(names: list[str]) -> dict[str, str]:
    """Only transparent original-family packages, once per group/geometry."""
    selected: dict[str, str] = {}
    for name in names:
        for geometry in REQUIRED_GEOMETRIES:
            prefix = "srp." + geometry + "_"
            if not name.startswith(prefix):
                continue
            bundle = name[len(prefix):].rsplit(".005jon.tar.xz", 1)[0]
            if (not bundle or ".005jon.tar.xz" not in name
                    or re.match(r"^(?:dvb[-_]?t|dtt|iptv|archiv)", bundle, re.I)):
                continue
            selected[bundle + "/" + geometry] = name
    if len(selected) < 8 or len(selected) > MAX_HEAD:
        raise ValueError("Unexpected SAT original archive count; manual review required")
    return dict(sorted(selected.items()))


class SameHostRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlsplit(newurl)
        if parsed.scheme != "https" or parsed.hostname != ALLOWED_HOST:
            raise ValueError("Unexpected redirect outside allowlisted SAT feed")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_safe(request):
    opener = urllib.request.build_opener(SameHostRedirect)
    return opener.open(request, timeout=25)


def fetch_catalogue() -> bytes:
    request = urllib.request.Request(CATALOG_URL, headers={"User-Agent": USER_AGENT})
    with open_safe(request) as response:
        if urllib.parse.urlsplit(response.geturl()).hostname != ALLOWED_HOST:
            raise ValueError("Catalogue escaped host allowlist")
        document = response.read(MAX_HTML + 1)
    if len(document) > MAX_HTML:
        raise ValueError("Oversized catalogue HTML")
    return document


def fetch_archive_head(name: str, access=None) -> dict[str, str]:
    if not FILENAME_RE.fullmatch(name):
        raise ValueError("Unsafe external archive filename")
    url = CATALOG_URL + urllib.parse.quote(name)
    request = urllib.request.Request(
        url, method="HEAD", headers={"User-Agent": USER_AGENT}
    )
    with (open_safe(request) if access is None else access.open(request)) as response:
        if urllib.parse.urlsplit(response.geturl()).hostname != ALLOWED_HOST:
            raise ValueError("Archive escaped host allowlist")
        meta = {
            "etag": response.headers.get("ETag", "").strip(),
            "last_modified": response.headers.get("Last-Modified", "").strip(),
            "content_length": response.headers.get("Content-Length", "").strip(),
        }
    if meta["content_length"] and not meta["content_length"].isdigit():
        raise ValueError("Invalid content length")
    return meta


def archive_digest(name, expected_length, budget, access=None):
    if not FILENAME_RE.fullmatch(name):
        raise ValueError("Unsafe external archive filename")
    limit = min(MAX_ARCHIVE_BYTES, budget)
    if limit < 32 or (expected_length and int(expected_length) > limit):
        raise ValueError("Archive exceeds transfer budget")
    request = urllib.request.Request(CATALOG_URL + urllib.parse.quote(name),
                                     headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"})
    with (open_safe(request) if access is None else access.open(request)) as response:
        length = response.headers.get("Content-Length", "")
        if (response.status != 200 or response.headers.get("Content-Range")
                or response.headers.get("Content-Encoding", "identity") != "identity"
                or (length and (not length.isdecimal() or not 32 <= int(length) <= limit))
                or (expected_length and length and int(expected_length) != int(length))):
            raise ValueError("Incomplete or oversized archive response")
        size = int(length or expected_length) if length or expected_length else None
        digest = hashlib.sha256()
        received = 0
        ending = b""
        flags = None
        ceiling = size if size is not None else limit
        while received <= ceiling:
            block = response.read(min(131072, ceiling + 1 - received))
            if not block:
                break
            if not received:
                if not block.startswith(b"\xfd7zXZ\x00") or len(block) < 12:
                    raise ValueError("Expected an XZ archive")
                flags = block[6:8]
            digest.update(block)
            received += len(block)
            ending = (ending + block)[-12:]
        if (received > limit or (size is not None and received != size)
                or len(ending) != 12 or ending[-2:] != b"YZ" or ending[8:10] != flags
                or int.from_bytes(ending[:4], "little") != zlib.crc32(ending[4:10])):
            raise ValueError("Incomplete XZ archive")
    return digest.hexdigest(), received


def scan_source(source: dict, baseline: dict,
                read_catalogue=fetch_catalogue,
                read_head=fetch_archive_head, read_digest=archive_digest, *, access=None) -> dict:
    if source["url"] != CATALOG_URL or baseline["url"] != CATALOG_URL:
        raise ValueError("Unexpected SAT feed URL")
    if access is None:
        document = read_catalogue()
    else:
        def parse_catalogue(body):
            catalog_names(body)
            return body.decode("latin-1")
        document = access.snapshot("catalogue", lambda: access.conditional(
            CATALOG_URL, {"User-Agent": USER_AGENT}, parse_catalogue, limit=MAX_HTML)).encode("latin-1")
    names = catalog_names(document)
    selected = requested_archives(names)
    metadata = {}
    def read_head_or_unavailable(filename):
        try:
            return read_head(filename) if access is None else fetch_archive_head(filename, access)
        except urllib.error.HTTPError as error:
            if error.code not in (405, 501):
                raise
            return {"head_unavailable": str(error.code)}

    for key, filename in selected.items():
        # A confirmed no-HEAD response is useful checkpoint evidence as well.
        # Save it so resuming at the next paced request never repeats it.
        head = (read_head_or_unavailable(filename) if access is None else access.snapshot(
            "head:" + filename, lambda: read_head_or_unavailable(filename)))
        metadata[key] = {"filename": filename, **head}
    # Pair dates only with a unique, local filename occurrence in an index row.
    visible_dates = {}
    pattern = r"(?<!\d)(?:\d{4}-\d{2}-\d{2}|\d{2}\.\d{2}\.\d{4})(?!\d)"
    for row in re.split(r"</tr>|\r?\n", document.decode("utf-8", errors="replace"), flags=re.I):
        text = re.sub(r"<[^>]*>", " ", row)
        dates = set(re.findall(pattern, text))
        if len(dates) != 1:
            continue
        found = [name for name in names if name in row or urllib.parse.quote(name) in row]
        if len(found) == 1:
            visible_dates.setdefault(found[0], set()).update(dates)
    index_dates = {name: next(iter(dates)) for name, dates in visible_dates.items() if len(dates) == 1}
    unavailable = [key for key, item in metadata.items()
                   if not item.get("etag") and not item.get("last_modified")]
    missing_head = len(unavailable)
    consumed = 0
    digest_errors = {}
    prior = baseline.get("last_discovery") or {}
    previous_snapshot = prior.get("snapshot") or baseline.get("snapshot") or {}
    same_catalogue = prior.get("html_sha256") == hashlib.sha256(document).hexdigest()
    for key in unavailable:
        item = metadata[key]
        old = previous_snapshot.get("representative_archive_metadata", {}).get(key, {})
        filename = item["filename"]
        if (access is not None and same_catalogue and old.get("filename") == filename
                and (old.get("content_sha256") or old.get("prior_content_sha256"))
                and (not item.get("content_length") or item["content_length"] == old.get("content_length"))):
            # No trustworthy archive validator: preserve prior evidence, but do not claim new coverage.
            item["prior_content_sha256"] = old.get("content_sha256") or old["prior_content_sha256"]
            digest_errors[key] = "Unchanged catalogue, no archive validator; previous bytes not downloaded again"
            continue
        if access is not None and same_catalogue:
            digest_errors[key] = "Unchanged catalogue without archive validators; review rather than redownload"
            continue
        try:
            size_hint = item.get("content_length")
            budget = MAX_CYCLE_BYTES - consumed
            checksum, size = (read_digest(filename, size_hint, budget) if access is None else
                              access.snapshot("digest:" + filename, lambda:
                                              list(archive_digest(filename, size_hint, budget, access))))
        except (http.client.HTTPException, OSError, ValueError) as error:
            digest_errors[key] = str(error)[:160]
            # A failed transfer can consume an unknown number of bytes.
            # Stop the fallback for this cycle to keep the total bounded.
            break
        item["content_sha256"] = checksum
        item["content_length"] = str(size)
        consumed += size
    unavailable = [key for key in unavailable if "content_sha256" not in metadata[key]]
    snapshot = {
        "archive_names": names,
        "representative_archive_metadata": metadata,
        "index_dates": index_dates,
    }
    current = hashlib.sha256(
        json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    previous = baseline.get("index_sha256")
    old_snapshot = baseline.get("snapshot")
    if unavailable:
        status = "METADATA_INCOMPLETE_REVIEW_NO_ADVANCE"
        candidates = [{"bundle": key, "filename": metadata[key]["filename"],
                       "reason": digest_errors.get(key, "No verified archive digest")}
                      for key in unavailable]
    elif previous == current and old_snapshot == snapshot:
        status = "UNCHANGED_SKIP"
        candidates = []
    elif previous is None:
        status = "INITIAL_BASELINE_REVIEW_REQUIRED"
        candidates = [{"bundle": key, "filename": val["filename"], "reason": "initial source registration"}
                      for key, val in metadata.items()]
    else:
        status = "CHANGED_REVIEW_REQUIRED"
        older = (old_snapshot or {}).get("representative_archive_metadata", {})
        candidates = [
            {"bundle": key, "filename": val["filename"], "reason": "metadata changed"}
            for key, val in metadata.items() if older.get(key) != val
        ]
        old_names = set((old_snapshot or {}).get("archive_names", []))
        for name in sorted(set(names) - old_names):
            candidates.append({"filename": name, "reason": "new catalogue archive name"})
        for name in sorted(old_names - set(names)):
            candidates.append({"filename": name, "reason": "catalogue archive removed"})
        if not candidates:
            candidates = [{"reason": "source catalogue metadata changed; review"}]
    return {
        "id": source["id"], "repo": None, "branch": None,
        "url": source["url"], "source_group": source["source_group"], "role": source["role"],
        "previous_sha": previous, "current_sha": current, "status": status,
        "changed_path_count": len(candidates),
        "archive_names_seen": len(names), "representative_head_requests": len(metadata),
        "candidates": candidates[:100], "candidate_list_truncated": len(candidates) > 100,
        "snapshot": snapshot,
        "html_sha256": hashlib.sha256(document).hexdigest(),
        "missing_head_validators": missing_head,
        "archive_digests_verified": missing_head - len(unavailable),
        "archive_bytes_verified": consumed,
        "no_binary_download": missing_head == 0,
    }
