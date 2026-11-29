"""api.weather.gov client: required User-Agent, ETag caching, retry with backoff."""

import logging
import time

import httpx
import redis
from django.conf import settings

logger = logging.getLogger(__name__)

_ETAGS = "sss:nws:etag"


class NWSNotConfigured(Exception):
    """NWS_USER_AGENT is not set; api.weather.gov requires a contact in the User-Agent."""


class NWSError(Exception):
    pass


class NWSClient:
    def __init__(self, user_agent=None, base_url=None, transport=None, sleep=time.sleep):
        self.user_agent = user_agent if user_agent is not None else settings.NWS_USER_AGENT
        if not self.user_agent:
            raise NWSNotConfigured("NWS_USER_AGENT is not set")
        self.base_url = (base_url or settings.NWS_API_BASE).rstrip("/")
        self._http = httpx.Client(
            base_url=self.base_url,
            headers={"User-Agent": self.user_agent, "Accept": "application/geo+json"},
            timeout=httpx.Timeout(15.0, connect=5.0),
            transport=transport,
        )
        self._sleep = sleep

    def _etags(self):
        return redis.Redis.from_url(settings.REDIS_URL, socket_timeout=3, decode_responses=True)

    def get_json(self, path, params=None, use_etag=False, attempts=3):
        """GET a JSON document. With use_etag, returns None when unchanged (HTTP 304)."""
        cache_key = f"{path}?{httpx.QueryParams(params or {})}"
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
                last_error = exc
            else:
                if response.status_code == 304:
                    return None
                if response.status_code == 200:
                    if etags is not None and response.headers.get("etag"):
                        etags.hset(_ETAGS, cache_key, response.headers["etag"])
                    return response.json()
                if response.status_code not in (429, 500, 502, 503, 504):
                    raise NWSError(
                        f"GET {path} -> HTTP {response.status_code}: {response.text[:200]}"
                    )
                last_error = NWSError(f"GET {path} -> HTTP {response.status_code}")
            if attempt < attempts - 1:
                self._sleep(2**attempt)
        raise NWSError(str(last_error))
