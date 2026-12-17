"""Shared request policy for the existing SAT source-watch adapters and guest browser."""
from contextlib import contextmanager
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
import math
from http.client import HTTPException
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request
from zoneinfo import ZoneInfo


class Deferred(RuntimeError):
    def __init__(self, reason, not_before):
        super().__init__(reason)
        self.not_before = not_before
        self.request = None
        self.http_status = None
        self.access_gate_only = False


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def retry_after(value, now):
    if not value:
        return None
    try:
        if str(value).strip().isdigit():
            return now + int(value)
        parsed = parsedate_to_datetime(value)
        if parsed.tzinfo is not None:
            return max(now, parsed.timestamp())
    except (TypeError, ValueError, OverflowError):
        pass
    return None


def next_cycle(now, hour=8):
    current = datetime.fromtimestamp(now, ZoneInfo("Europe/Bratislava"))
    thursday = (current + timedelta(days=(3 - current.weekday()) % 7)).replace(
        hour=hour, minute=0, second=0, microsecond=0)
    if thursday <= current:
        thursday += timedelta(days=7)
    return thursday.timestamp()


def https_host(url):
    p = urlsplit(url)
    if p.scheme != "https" or not p.hostname or p.username or p.password or p.port not in (443, None):
        raise ValueError("Expected a public HTTPS URL with no credentials")
    return p.hostname.lower()


class Access:
    def __init__(self, source, entry, hosts, policy=None, *,
                 clock=time.time, sleep=time.sleep, connect=None, save=lambda: None):
        self.source, self.entry, self.hosts = source, entry, hosts
        self.policy = policy or {}
        self.clock, self.sleep = clock, sleep
        self.connect = connect or build_opener(NoRedirect()).open
        self.save = save
        self.base = source.get("initial_interval_seconds",
                               self.policy.get("default_interval_seconds", 0.15))
        self.minimum = source.get("server_min_interval_seconds", 0)

    @property
    def state(self):
        return self.entry.setdefault("access", {})

    def deadline(self, host=None):
        h = self.hosts.get(host, {}) if host else {}
        return max(self.state.get("not_before", 0), h.get("not_before", 0))

    def before(self, url, *, wait=True):
        host = https_host(url)
        now = self.clock()
        deadline = self.deadline(host)
        if deadline > now:
            raise Deferred("SERVER_COOLDOWN_NO_ADVANCE", deadline)
        h = self.hosts.get(host, {})
        pace = max(self.minimum, self.state.get("last_working_interval", self.base),
                   self.state.get("interval", self.base), h.get("interval", 0))
        start = max(self.state.get("last_finished", 0), h.get("last_finished", 0)) + pace
        # A normal navigation gap is not a server cooldown. Schedule long waits elsewhere.
        if start > now:
            if not wait or start - now > self.policy.get("max_inline_gap_seconds", 3):
                raise Deferred("SOURCE_PACING_NO_ADVANCE", start)
            self.sleep(start - now)
        return host

    def observe(self, url, status, elapsed=0, headers=None, *, save=True):
        now = self.clock()
        host = https_host(url)
        h = self.hosts.setdefault(host, {})
        s = self.state
        headers = headers or {}
        s["last_finished"] = h["last_finished"] = now
        s["http_status"] = status
        interval = max(self.minimum, s.get("interval", self.base))
        pressure = status in (0, 408, 429, 500, 502, 503, 504)
        if pressure or elapsed >= self.policy.get("slow_response_seconds", 3):
            s["interval"] = min(max(self.minimum, 30), max(self.base, 0.25, interval * 1.75))
        elif 200 <= status < 400:
            s["last_successful_request"] = now
            s["interval"] = max(self.minimum, self.base, interval * 0.75)
            s["last_working_interval"] = s["interval"]
            s["failures"] = h["failures"] = 0
        h["interval"] = s["interval"] if pressure else max(0, h.get("interval", 0) * 0.6)
        until = retry_after(headers.get("Retry-After"), now)
        if headers.get("RateLimit-Remaining") == "0":
            reset = headers.get("RateLimit-Reset", "")
            if reset.isdigit() and len(reset) <= 10:
                until = max(until or 0, now + int(reset))
        if (headers.get("X-RateLimit-Remaining") == "0"
                and str(headers.get("X-RateLimit-Reset", "")).isdigit()):
            until = max(until or 0, int(headers["X-RateLimit-Reset"]))
        if pressure or (status == 403 and until):
            window = next_cycle(now, self.policy.get("next_cycle_hour", 8))
            for record in (s, h):
                if record.get("retry_window") != window:
                    record.update(retry_window=window, failures=0, rate_limit_hits=0)
                record["failures"] = record.get("failures", 0) + 1
                if status in (403, 429):
                    record["rate_limit_hits"] = record.get("rate_limit_hits", 0) + 1
            attempts = max(s["failures"], h["failures"],
                           s.get("rate_limit_hits", 0), h.get("rate_limit_hits", 0))
            if until is None:
                until = now + min(900, self.policy.get("backoff_seconds", 30) *
                                  2 ** min(8, attempts - 1))
            if attempts > self.policy.get("retries_per_cycle", 1):
                until = max(until, window)
        if until and until > now:
            s["not_before"] = max(s.get("not_before", 0), until)
            h["not_before"] = max(h.get("not_before", 0), until)
        if save:
            self.save()
        # Even Retry-After: 0 is not a reason to spin after the server refused a request.
        if pressure or (status == 403 and until):
            error = Deferred("SERVER_LIMIT_NO_ADVANCE" if status in (403, 429) else
                             "SERVER_UNAVAILABLE_NO_ADVANCE", max(now, self.deadline(host)))
            error.http_status = status
            raise error

    @contextmanager
    def open(self, request, timeout=25, *, allowed_hosts=None, allowed_url=None):
        """Gate each wire request, including bounded redirects; never change auth scope."""
        initial_url = request.full_url
        original = https_host(initial_url)
        allowed = {original} if allowed_hosts is None else allowed_hosts
        visited = set()
        if original not in allowed or (allowed_url and not allowed_url(initial_url)):
            raise ValueError("Unexpected initial request URL")

        def can_remember(url):
            parts = urlsplit(url)
            return (https_host(url) == original and not (parts.query or parts.fragment)
                    and request.get_method() in ("GET", "HEAD")
                    and not {k.lower() for k, _ in request.header_items()} &
                    {"authorization", "cookie", "proxy-authorization"})

        # Remember only anonymous, same-host permanent redirects. The
        # destination must remain within the caller's current allowlist.
        key = ("permanent_redirect:" + request.get_method() + ":" + initial_url
               if can_remember(initial_url) else None)
        work = self.entry.get("in_progress", {})
        saved = work.get(key) if key else None
        if saved:
            chain, dest = saved["visited"], saved["url"]
            if (not chain or chain[0] != initial_url or len(chain) >= 4
                    or len(chain) != len(set(chain)) or dest in chain
                    or any(not can_remember(url) or (allowed_url and not allowed_url(url))
                           for url in [*chain, dest])):
                raise ValueError("Invalid persisted redirect continuation")
            # A denied request has not consumed a persisted hop.
            chain = list(chain)
            visited = set(chain)
            request = Request(dest, headers=dict(request.header_items()), method=request.get_method())
        else:
            chain = []
        remember_chain = bool(key)
        for _ in range(4 - len(visited)):
            url = request.full_url
            host = https_host(url)
            if host not in allowed or url in visited or (allowed_url and not allowed_url(url)):
                raise ValueError("Unexpected redirect host or loop")
            visited.add(url)
            chain.append(url)
            try:
                self.before(url)
            except Deferred as error:
                error.access_gate_only = True
                # The blocked next request can differ from the last successful request.
                # Do not log query strings (which can contain temporary credentials).
                parts = urlsplit(url)
                error.request = {"method": request.get_method(),
                                 "url": urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))}
                raise
            self.entry["request_resume"] = {"method": request.get_method(), "url": url}
            # Save the pending operation before sending it, not just on completion.
            self.save()
            start = self.clock()
            try:
                response = self.connect(request, timeout=timeout)
            except HTTPError as error:
                with error:
                    self.observe(url, error.code, self.clock() - start, error.headers)
                    if error.code == 304:
                        if key:
                            self.entry.get("in_progress", {}).pop(key, None)
                        yield error
                        return
                    location = error.headers.get("Location")
                    if error.code not in (301, 302, 303, 307, 308) or not location:
                        raise
                    dest = urljoin(url, location)
                    target = https_host(dest)
                    if target not in allowed or (allowed_url and not allowed_url(dest)):
                        raise ValueError("Redirect left the adapter allowlist")
                    if dest in visited or len(visited) >= 4:
                        raise ValueError("Unexpected redirect loop or too many redirects")
                    remember_chain = remember_chain and error.code in (301, 308) and can_remember(dest)
                    if remember_chain:
                        self.entry.setdefault("in_progress", {})[key] = {
                            "url": dest, "visited": list(chain),
                        }
                        self.save()
                    if self.deadline(host) > self.clock():
                        raise Deferred("SERVER_COOLDOWN_NO_ADVANCE", self.deadline(host))
                    headers = {k: v for k, v in request.header_items()
                               if target == host or k.lower() not in ("authorization", "cookie",
                                                                     "if-none-match", "if-modified-since")}
                    request = Request(dest, headers=headers, method=request.get_method())
                    continue
            except (URLError, OSError, HTTPException):
                self.observe(url, 0, self.clock() - start)
                raise
            with response:
                if response.geturl() != url:
                    raise ValueError("Transport must not follow redirects outside the pacing gate")
                try:
                    yield response
                except (URLError, OSError, HTTPException):
                    self.observe(url, 0, self.clock() - start)
                    raise
                else:
                    if key:
                        self.entry.get("in_progress", {}).pop(key, None)
                    self.observe(url, response.status, self.clock() - start, response.headers)
            return
        raise ValueError("Too many redirects")

    def snapshot(self, key, read):
        """Cache completed adapter steps across interruption of this source, not across a fresh pass."""
        work = self.entry.setdefault("in_progress", {})
        if key not in work:
            work[key] = read()
            self.save()
        return work[key]

    def conditional(self, url, headers, parse, *, key="http_discovery", limit=1_000_000,
                    allowed_hosts=None, allowed_url=None):
        """Persist validated structured data rather than downloaded pages or binary payloads."""
        old = self.entry.get(key, {})
        headers = dict(headers)
        if old.get("url") == url and "value" in old:
            for field, name in (("etag", "If-None-Match"), ("last_modified", "If-Modified-Since")):
                if old.get(field):
                    headers[name] = old[field]
        with self.open(Request(url, headers=headers), allowed_hosts=allowed_hosts,
                       allowed_url=allowed_url) as response:
            if response.status == 304:
                if old.get("url") != url or "value" not in old:
                    raise ValueError("304 without a cached validated snapshot")
                return old["value"]
            raw = response.read(limit + 1)
            length = response.headers.get("Content-Length")
            if (response.status != 200 or not raw or len(raw) > limit
                    or (length is not None and (not length.isdecimal() or int(length) != len(raw)))):
                raise ValueError("Incomplete HTTP discovery payload")
            value = parse(raw)
            self.entry[key] = {"url": url, "etag": response.headers.get("ETag"),
                               "last_modified": response.headers.get("Last-Modified"), "value": value}
        self.save()
        return value


def valid_interval(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 86400
