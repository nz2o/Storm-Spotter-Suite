"""Talks to the APRS monitor's API (FR-168) with this site's key. The app's server is the
only caller; browsers never reach the monitor."""

import httpx
from django.conf import settings


class MonitorUnavailable(Exception):
    """The monitor couldn't be reached or refused the call."""


class NotConfigured(MonitorUnavailable):
    def __init__(self):
        super().__init__("APRS_MONITOR_URL and APRS_MONITOR_KEY aren't set")


def configured():
    return bool(settings.APRS_MONITOR_URL and settings.APRS_MONITOR_KEY)


def _call(method, path, **kwargs):
    if not configured():
        raise NotConfigured()
    try:
        response = httpx.request(
            method,
            settings.APRS_MONITOR_URL + path,
            headers={
                "Authorization": f"Bearer {settings.APRS_MONITOR_KEY}",
                "User-Agent": "storm-spotter-suite",
                "Accept": "application/json",
            },
            timeout=10,
            **kwargs,
        )
    except httpx.HTTPError as exc:
        raise MonitorUnavailable(f"Can't reach the monitor: {exc.__class__.__name__}") from exc
    if response.status_code == 401:
        raise MonitorUnavailable("The monitor doesn't know this site's key (APRS_MONITOR_KEY)")
    if response.status_code == 404:
        return None
    if response.status_code >= 400:
        try:
            message = response.json().get("error", "")
        except ValueError:
            message = ""
        raise MonitorUnavailable(f"Monitor said {response.status_code} {message}".strip())
    try:
        return response.json()
    except ValueError as exc:
        raise MonitorUnavailable("The monitor's reply wasn't JSON") from exc


def get(path, params=None):
    return _call("GET", path, params=params or {})


def put_config(body):
    return _call("PUT", "/v1/config", json=body)
