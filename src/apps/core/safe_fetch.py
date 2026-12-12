"""Fetch something an administrator pointed the server at, without letting that become a
way into the server's own network (SSRF).

http(s) only, no user:password in the URL, standard ports, and addresses on the public
internet only (unless allow_private): checked before connecting, again on the address
actually connected to, and on every redirect. Size-capped while reading.
(apps.reports.photos.safe_get is the photo-specific version of the same rules.)
"""

import ipaddress
import socket
from urllib.parse import urljoin

import httpx

TIMEOUT = 15


class FetchError(Exception):
    pass


def _ip_ok(text, allow_private):
    try:
        ip = ipaddress.ip_address(text.split("%")[0])
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    if ip.is_multicast or ip.is_unspecified:
        return False
    return True if allow_private else ip.is_global


def check_url(url, allow_private=False):
    try:
        parsed = httpx.URL(url)
    except Exception as exc:  # noqa: BLE001
        raise FetchError("That isn't a usable URL.") from exc
    if parsed.scheme not in ("http", "https") or not parsed.host:
        raise FetchError("Only http:// and https:// URLs can be fetched.")
    if parsed.userinfo:
        raise FetchError("URLs with a user name or password can't be fetched.")
    if not allow_private and parsed.port not in (None, 80, 443):
        raise FetchError("Only the standard web ports (80, 443) are allowed.")
    try:
        infos = socket.getaddrinfo(parsed.host, parsed.port or 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise FetchError("That host couldn't be found.") from exc
    if not infos or not all(_ip_ok(info[4][0], allow_private) for info in infos):
        raise FetchError("That address isn't on the public internet.")


def _size(n):
    return f"{n / (1024 * 1024):.1f} MB" if n >= 1024 * 1024 else f"{n // 1024} KB"


def record(resp, detail="placefile fetch"):
    """Into the upstream monitor (Config → Status), so a 429 here is counted too."""
    from apps.core import upstream

    upstream.record(
        resp.url.host,
        upstream.outcome_for_status(resp.status_code),
        retry_after=upstream.parse_retry_after(resp.headers.get("retry-after")),
        detail=detail,
    )


def get(url, max_bytes, user_agent, allow_private=False, hops=3, accept="*/*"):
    """(bytes, final url, content type). Raises FetchError."""
    headers = {"User-Agent": user_agent, "Accept": accept}
    with httpx.Client(timeout=TIMEOUT, follow_redirects=False, headers=headers) as client:
        for _ in range(hops + 1):
            check_url(url, allow_private)
            try:
                with client.stream("GET", url) as resp:
                    stream = resp.extensions.get("network_stream")
                    peer = stream.get_extra_info("server_addr") if stream is not None else None
                    if peer and not _ip_ok(str(peer[0]), allow_private):
                        raise FetchError("That address isn't on the public internet.")
                    if resp.is_redirect:
                        url = urljoin(str(resp.url), resp.headers.get("location", ""))
                        continue
                    record(resp)
                    if resp.status_code != 200:
                        raise FetchError(f"The server answered HTTP {resp.status_code}.")
                    length = resp.headers.get("content-length", "")
                    too_big = f"It's larger than the {_size(max_bytes)} allowed."
                    if length.isdigit() and int(length) > max_bytes:
                        raise FetchError(f"{too_big[:-1]} ({_size(int(length))}).")
                    data = bytearray()
                    for chunk in resp.iter_bytes():
                        data.extend(chunk)
                        if len(data) > max_bytes:
                            raise FetchError(too_big)
                    ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                    return bytes(data), str(resp.url), ctype
            except httpx.HTTPError as exc:
                raise FetchError(f"Couldn't download it ({type(exc).__name__}).") from exc
    raise FetchError("Too many redirects.")
