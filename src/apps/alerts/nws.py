"""HTTP clients for NOAA sources: api.weather.gov (NWSClient) and spc.noaa.gov (SpcClient).

Both send the deployment's NWS_USER_AGENT (app name + operator contact), cache ETags in
Redis so unchanged documents cost a 304, and retry 429/5xx with exponential backoff. An
HTTP 403 (the host's CDN refusing this server) isn't retried: the host is paused (see
apps.core.upstream) and calls fail at once until the pause ends.
"""

import logging
import time

import httpx
import redis
from django.conf import settings

logger = logging.getLogger(__name__)

# Remembered ETags (URL -> ETag). Versioned: v2 (2026-12-06) dropped ETags that older
# releases saved before a crash, which left SPC outlooks stuck at 304 and never stored;
# the first poll after upgrading fetches each feed in full once.
_ETAGS = "sss:nws:etag:v2"
_RETRYABLE = {429, 500, 502, 503, 504}


class NWSNotConfigured(Exception):
    """NWS_USER_AGENT is not set; api.weather.gov requires a contact in the User-Agent."""


class NWSError(Exception):
    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


class NWSRateLimited(NWSError):
    """The host answered 429 (or is cooling down after one). Not retried right away."""

    def __init__(self, message, retry_after=None):
        super().__init__(message, status_code=429)
        self.retry_after = retry_after


class NWSBlocked(NWSError):
    """The host answered 403 (its CDN refusing this server's address), or is paused after
    one. Never retried in place."""

    def __init__(self, message, retry_after=None):
        super().__init__(message, status_code=403)
        self.retry_after = retry_after


# A short Retry-After is waited out in place; anything longer ends the call and the host
# cools down (see apps.core.upstream), so a whole poll doesn't stall.
MAX_INLINE_RETRY_AFTER = 10


class _NoaaClient:
    accept = "*/*"
    timeout = httpx.Timeout(15.0, connect=5.0)

    def __init__(self, base_url, user_agent=None, transport=None, sleep=time.sleep):
        self.user_agent = user_agent if user_agent is not None else settings.NWS_USER_AGENT
        if not self.user_agent:
            raise NWSNotConfigured("NWS_USER_AGENT is not set")
        self.base_url = base_url.rstrip("/")
        self._http = httpx.Client(
            base_url=self.base_url,
            headers={"User-Agent": self.user_agent, "Accept": self.accept},
            timeout=self.timeout,
            transport=transport,
            follow_redirects=True,
        )
        self._sleep = sleep

    def _etags(self):
        return redis.Redis.from_url(settings.REDIS_URL, socket_timeout=3, decode_responses=True)

    @property
    def host(self):
        return httpx.URL(self.base_url).host

    def _get(self, path, params=None, use_etag=False, attempts=3, remember=True):
        """The 200 response, or None for 304 Not Modified (only with use_etag).

        remember=False: the new ETag is held back until commit_etag(path), so a caller
        that fails (or is killed) before it has stored what it fetched doesn't mark that
        version as seen; the next poll fetches it again.

        Every attempt is recorded in the upstream monitor. HTTP 429 honours Retry-After;
        while the host is cooling down after a 429, no request is made at all.
        """
        from apps.core import upstream

        remaining = upstream.cooldown_remaining(self.host)
        if remaining:
            if upstream.pause_reason(self.host) == "blocked":
                raise NWSBlocked(
                    f"{self.host} refused this server (HTTP 403); paused, "
                    f"{remaining // 60 + 1} min left",
                    retry_after=remaining,
                )
            raise NWSRateLimited(
                f"{self.host} is cooling down after a rate limit ({remaining}s left)",
                retry_after=remaining,
            )
        cache_key = f"{self.base_url}{path}?{httpx.QueryParams(params or {})}"
        headers = {}
        etags = self._etags() if use_etag else None
        if etags is not None:
            etag = etags.hget(_ETAGS, cache_key)
            if etag:
                headers["If-None-Match"] = etag

        last_error = None
        for attempt in range(attempts):
            try:
                response = self._http.get(path, params=params, headers=headers)
            except httpx.TransportError as exc:
                upstream.record(self.host, "timeout", detail=f"GET {path}")
                last_error = NWSError(f"GET {path}: {exc}")
            else:
                upstream.record(
                    self.host,
                    upstream.outcome_for_status(response.status_code),
                    retry_after=upstream.parse_retry_after(response.headers.get("retry-after")),
                    detail=f"GET {path}",
                )
                if response.status_code == 304:
                    return None
                if response.status_code == 200:
                    if etags is not None and response.headers.get("etag"):
                        if remember:
                            etags.hset(_ETAGS, cache_key, response.headers["etag"])
                        else:
                            self._pending_etags[cache_key] = response.headers["etag"]
                    return response
                if response.status_code == 429:
                    wait = upstream.parse_retry_after(response.headers.get("retry-after"))
                    if wait is None or wait > MAX_INLINE_RETRY_AFTER or attempt == attempts - 1:
                        raise NWSRateLimited(
                            f"GET {path} -> HTTP 429 (Retry-After {wait})", retry_after=wait
                        )
                    self._sleep(wait)
                    continue
                if response.status_code == 403:
                    raise NWSBlocked(f"GET {path} -> HTTP 403 (this server's address is refused)")
                error = NWSError(
                    f"GET {path} -> HTTP {response.status_code}: {response.text[:200]}",
                    status_code=response.status_code,
                )
                if response.status_code not in _RETRYABLE:
                    raise error
                last_error = error
            if attempt < attempts - 1:
                self._sleep(2**attempt)
        raise last_error

    @property
    def _pending_etags(self):
        if not hasattr(self, "_held"):
            self._held = {}
        return self._held

    def commit_etag(self, path, params=None):
        """Save the ETag held back by a remember=False fetch of this URL (if any)."""
        cache_key = f"{self.base_url}{path}?{httpx.QueryParams(params or {})}"
        etag = self._pending_etags.pop(cache_key, None)
        if etag:
            self._etags().hset(_ETAGS, cache_key, etag)

    def forget_etag(self, path, params=None):
        """Drop the remembered ETag for a URL, so the next use_etag request fetches it in
        full. Call it when a fetched response couldn't be processed: otherwise every later
        poll gets 304 and that version is never processed (it would wait for the next
        change upstream)."""
        cache_key = f"{self.base_url}{path}?{httpx.QueryParams(params or {})}"
        try:
            self._etags().hdel(_ETAGS, cache_key)
        except redis.RedisError:
            logger.warning("Could not forget the ETag for %s", cache_key)

    def get_json(self, path, params=None, use_etag=False, remember=True):
        response = self._get(path, params, use_etag, remember=remember)
        return None if response is None else response.json()

    def get_text(self, path, params=None, use_etag=False, remember=True):
        response = self._get(path, params, use_etag, remember=remember)
        return None if response is None else response.text

    def get_bytes(self, path):
        return self._get(path).content


class NWSClient(_NoaaClient):
    accept = "application/geo+json"

    def __init__(self, user_agent=None, base_url=None, transport=None, sleep=time.sleep):
        super().__init__(base_url or settings.NWS_API_BASE, user_agent, transport, sleep)


class SpcClient(_NoaaClient):
    def __init__(self, user_agent=None, base_url=None, transport=None, sleep=time.sleep):
        super().__init__(base_url or settings.SPC_BASE_URL, user_agent, transport, sleep)


class WeatherGovClient(_NoaaClient):
    """www.weather.gov's own files (the Graphical Hazardous Weather Outlook's JSON)."""

    accept = "application/json"

    def __init__(self, user_agent=None, base_url=None, transport=None, sleep=time.sleep):
        super().__init__(base_url or settings.NWS_WEB_BASE, user_agent, transport, sleep)


class WeatherGovFileClient(WeatherGovClient):
    """www.weather.gov's other data files (NOAA Weather Radio coverage is a .js file)."""

    accept = "*/*"


class IemClient(_NoaaClient):
    """The Iowa Environmental Mesonet's JSON API (current surface observations)."""

    accept = "application/json"

    def __init__(self, user_agent=None, base_url=None, transport=None, sleep=time.sleep):
        super().__init__(base_url or settings.IEM_API_BASE, user_agent, transport, sleep)


class NwpsClient(_NoaaClient):
    """NOAA's National Water Prediction Service API (river gauges)."""

    accept = "application/json"
    # Its /gauges bounding-box query can take well over 15 s when the service is busy.
    timeout = httpx.Timeout(45.0, connect=10.0)

    def __init__(self, user_agent=None, base_url=None, transport=None, sleep=time.sleep):
        super().__init__(base_url or settings.NWPS_API_BASE, user_agent, transport, sleep)


class IemSpcClient(IemClient):
    """IEM's SPC outlooks and MDs (apps.alerts.spc_source): these can take 20 s or more."""

    timeout = httpx.Timeout(60.0, connect=10.0)
