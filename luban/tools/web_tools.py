"""SSRF-guarded `web_fetch` LangChain tool."""

from __future__ import annotations

import ipaddress
import json
import socket
from urllib.parse import urljoin, urlsplit

import httpx
from langchain_core.tools import BaseTool, tool

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_CGNAT_NETWORK = ipaddress.IPv4Network("100.64.0.0/10")
_MAX_REDIRECTS = 5
_DEFAULT_MAX_CHARS = 20000
_MIN_MAX_CHARS = 1
_MAX_ALLOWED_CHARS = 100000
_DEFAULT_TIMEOUT = 15.0


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True if `ip` targets loopback, private, link-local, CGNAT, or special space."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return _is_blocked_ip(ip.ipv4_mapped)
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return True
    return isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NETWORK


def validate_public_http_url(url: str) -> str | None:
    """Validate that `url` uses http/https and resolves only to public IP addresses.

    Returns an error message when blocked, or `None` if safe to fetch.
    """
    parsed = urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        return f"Blocked URL scheme {parsed.scheme!r}: only http and https are allowed."

    hostname = parsed.hostname
    if not hostname:
        return "Blocked URL: missing hostname."

    lowered = hostname.lower().rstrip(".")
    if lowered == "localhost" or lowered.endswith(".localhost"):
        return f"Blocked URL host {hostname!r}: loopback/local addresses are not allowed."

    try:
        literal_ip = ipaddress.ip_address(hostname)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if _is_blocked_ip(literal_ip):
            return f"Blocked URL target {hostname!r}: private/loopback/link-local IP is forbidden."
        return None

    port = parsed.port or (443 if scheme == "https" else 80)
    try:
        addr_infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        return f"Blocked URL host {hostname!r}: DNS resolution failed ({exc})."

    if not addr_infos:
        return f"Blocked URL host {hostname!r}: DNS returned no addresses."

    for info in addr_infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        try:
            resolved_ip = ipaddress.ip_address(raw_ip)
        except ValueError:
            return f"Blocked URL host {hostname!r}: unparseable resolved address {raw_ip!r}."
        if _is_blocked_ip(resolved_ip):
            return (
                f"Blocked URL host {hostname!r}: resolved to forbidden "
                f"private/loopback/link-local IP {raw_ip}."
            )

    return None


def create_web_fetch_tool() -> BaseTool:
    """Create the SSRF-guarded `web_fetch` tool."""

    @tool("web_fetch")
    def web_fetch_tool(url: str, max_chars: int = _DEFAULT_MAX_CHARS) -> str:
        """Fetch text content from a public HTTP/HTTPS URL with SSRF protection.

        Args:
            url: Target public http:// or https:// URL.
            max_chars: Maximum response characters to return (clamped to 1..100000).
        """
        clamped_chars = max(_MIN_MAX_CHARS, min(_MAX_ALLOWED_CHARS, max_chars))
        max_bytes = min(2_000_000, max(65_536, clamped_chars * 4))
        current_url = url.strip()

        for _ in range(_MAX_REDIRECTS + 1):
            if (err := validate_public_http_url(current_url)) is not None:
                return json.dumps(
                    {"success": False, "url": current_url, "error": err},
                    ensure_ascii=False,
                )

            try:
                with httpx.stream(
                    "GET",
                    current_url,
                    timeout=_DEFAULT_TIMEOUT,
                    follow_redirects=False,
                    headers={"User-Agent": "Luban/0.1"},
                ) as response:
                    if 300 <= response.status_code < 400 and (
                        location := response.headers.get("location")
                    ):
                        current_url = urljoin(current_url, location)
                        continue

                    chunks: list[bytes] = []
                    total_bytes = 0
                    byte_truncated = False
                    for chunk in response.iter_bytes(chunk_size=16_384):
                        if not chunk:
                            continue
                        remaining = max_bytes - total_bytes
                        if len(chunk) > remaining:
                            chunks.append(chunk[:remaining])
                            byte_truncated = True
                            break
                        chunks.append(chunk)
                        total_bytes += len(chunk)

                    encoding = response.encoding or "utf-8"
                    body = b"".join(chunks).decode(encoding, errors="replace")
                    truncated = byte_truncated or len(body) > clamped_chars
                    return json.dumps(
                        {
                            "success": 200 <= response.status_code < 400,
                            "url": str(response.url),
                            "status_code": response.status_code,
                            "content_type": response.headers.get("content-type", ""),
                            "truncated": truncated,
                            "content": body[:clamped_chars],
                            "error": (
                                None
                                if 200 <= response.status_code < 400
                                else f"HTTP status {response.status_code}"
                            ),
                        },
                        ensure_ascii=False,
                    )
            except httpx.HTTPError as exc:
                return json.dumps(
                    {"success": False, "url": current_url, "error": f"HTTP fetch failed: {exc}"},
                    ensure_ascii=False,
                )

        return json.dumps(
            {
                "success": False,
                "url": current_url,
                "error": f"Blocked URL: exceeded maximum of {_MAX_REDIRECTS} redirects.",
            },
            ensure_ascii=False,
        )

    return web_fetch_tool
