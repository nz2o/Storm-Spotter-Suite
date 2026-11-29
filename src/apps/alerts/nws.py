"""HTTP clients for NOAA sources: api.weather.gov (NWSClient) and spc.noaa.gov (SpcClient).

Both send the deployment's NWS_USER_AGENT (app name + operator contact), cache ETags in
Redis so unchanged documents cost a 304, and retry 429/5xx with exponential backoff.
"""

import logging
import time

import httpx
import redis
from django.conf import settings

logger = logging.getLogger(__name__)

_ETAGS = "sss:nws:etag"
_RETRYABLE = {429, 500, 502, 503, 504}


class NWSNotConfigured(Exception):
    """NWS_USER_AGENT is not set; api.weather.gov requires a contact in the User-Agent."""


class NWSError(Exception):
    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


class _NoaaClient:
    accept = "*/*"

    def __init__(self, base_url, user_agent=None, transport=None, sleep=time.sleep):
        self.user_agent = user_agent if user_agent is not None else settings.NWS_USER_AGENT
        if not self.user_agent:
            raise NWSNotConfigured("NWS_USER_AGENT is not set")
        self.base_url = base_url.rstrip("/")
        self._http = httpx.Client(
            base_url=self.base_url,
            headers={"User-Agent": self.user_agent, "Accept": self.accept},
            timeout=httpx.Timeout(15.0, connect=5.0),
            transport=transport,
            follow_redirects=True,
        )
        self._sleep = sleep

    def _etags(self):
        return redis.Redis.from_url(settings.REDIS_URL, socket_timeout=3, decode_responses=True)

    def _get(self, path, params=None, use_etag=False, attempts=3):
        """The 200 response, or None for 304 Not Modified (only with use_etag)."""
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
                last_error = NWSError(f"GET {path}: {exc}")
            else:
                if response.status_code == 304:
                    return None
                if response.status_code == 200:
                    if etags is not None and response.headers.get("etag"):
                        etags.hset(_ETAGS, cache_key, response.headers["etag"])
                    return response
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

    def get_json(self, path, params=None, use_etag=False):
        response = self._get(path, params, use_etag)
        return None if response is None else response.json()

    def get_text(self, path, params=None, use_etag=False):
        response = self._get(path, params, use_etag)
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
