"""Fetch something an administrator pointed the server at, without letting that become a
way into the server's own network (SSRF).

http(s) only, no user:password in the URL, standard ports, and addresses on the public
internet only (unless allow_private): checked before connecting, and again by the
connection itself, which connects only to an address it has just looked up and checked (so
a name can't be pointed somewhere private in between: DNS rebinding), on every redirect.
Size-capped while reading.
(apps.reports.photos.safe_get is the photo-specific version of the same rules.)
"""

import ipaddress
import socket
from urllib.parse import urljoin

import httpcore
import httpx

TIMEOUT = 15


class FetchError(Exception):
    pass


class _CheckedBackend(httpcore.SyncBackend):
    """Looks the host up itself and connects only to addresses that pass `allowed`, so the
    address checked is the address used. TLS still verifies the certificate against the
    host name (httpcore passes it separately)."""

    def __init__(self, allowed, refuse):
        self.allowed, self.refuse = allowed, refuse

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise httpcore.ConnectError(str(exc)) from exc
        addresses = list(dict.fromkeys(info[4][0] for info in infos))
        if not addresses or not all(self.allowed(a) for a in addresses):
            raise self.refuse()
        last = None
        for address in addresses:
            try:
                return super().connect_tcp(address, port, timeout, local_address, socket_options)
            except httpcore.ConnectError as exc:
                last = exc
        raise last


def checked_transport(allowed, refuse):
    """An httpx transport whose every connection goes through _CheckedBackend. Never via a
    proxy from the environment: the proxy, not the page, would be what's checked."""
    transport = httpx.HTTPTransport(trust_env=False)
    # httpx has no public hook for the network backend; this is the pool it would build,
    # with the backend swapped in (tests/test_safe_fetch.py fails if that stops working).
    transport._pool = httpcore.ConnectionPool(
        ssl_context=httpx.create_ssl_context(trust_env=False),
        network_backend=_CheckedBackend(allowed, refuse),
    )
    return transport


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
    transport = checked_transport(
        lambda ip: _ip_ok(ip, allow_private),
        lambda: FetchError("That address isn't on the public internet."),
    )
    with httpx.Client(
        timeout=TIMEOUT, follow_redirects=False, headers=headers, transport=transport,
        trust_env=False,
    ) as client:  # fmt: skip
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
