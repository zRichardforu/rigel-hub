"""SSRF prevention and bounded URL fetching for untrusted external webpages."""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

import httpx


class SSRFError(ValueError):
    """Raised when a URL or redirect target violates SSRF policy."""


_BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
    "metadata",
    "instance-data",
}

_BLOCKED_NETWORKS = [
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
    ipaddress.ip_network("255.255.255.255/32"),
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("ff00::/8"),
]


def is_ip_forbidden(ip_str: str) -> bool:
    """Return True if IP address is private, loopback, link-local, metadata, or reserved."""
    try:
        addr = ipaddress.ip_address(ip_str.split("%")[0])
    except ValueError:
        return True
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    ):
        return True
    return any(addr in net for net in _BLOCKED_NETWORKS)


def validate_public_url(url: str, resolve_dns: bool = True) -> list[str]:
    """Validate URL scheme, host, and resolved DNS addresses against SSRF policy."""
    if not url or len(url) > 4096:
        raise SSRFError("URL is empty or exceeds maximum length")
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https"):
        raise SSRFError(f"Blocked URL scheme: {parsed.scheme!r}")
    if parsed.username or parsed.password:
        raise SSRFError("URLs with embedded credentials are not allowed")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise SSRFError("URL has no hostname")
    if host in _BLOCKED_HOSTNAMES or host.endswith(".local") or host.endswith(".internal"):
        raise SSRFError(f"Blocked internal hostname: {host}")

    # Direct IP literal check first
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if is_ip_forbidden(host):
            raise SSRFError(f"Blocked non-public IP literal: {host}")
        return [host]

    if not resolve_dns:
        return []

    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFError(f"DNS resolution failed for {host}: {exc}") from exc
    if not infos:
        raise SSRFError(f"No DNS records returned for {host}")

    resolved: list[str] = []
    for info in infos:
        ip_str = info[4][0]
        if is_ip_forbidden(ip_str):
            raise SSRFError(f"Host {host} resolved to forbidden IP {ip_str}")
        if ip_str not in resolved:
            resolved.append(ip_str)
    return resolved


@dataclass
class FetchedResource:
    """Bounded HTTP fetch result."""

    final_url: str
    status_code: int
    content_type: str
    body: bytes
    truncated: bool


async def safe_fetch(
    url: str,
    *,
    timeout_s: float = 12.0,
    max_bytes: int = 1_500_000,
    max_redirects: int = 5,
    resolve_dns: bool = True,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FetchedResource:
    """Fetch a public HTTP/HTTPS URL with redirect validation and strict byte caps."""
    current = url.strip()
    headers = {
        "User-Agent": "RigelHubResearchBot/1.0 (+local-personal-hub)",
        "Accept": "text/html,application/xhtml+xml,application/pdf,text/plain;q=0.9,*/*;q=0.5",
    }

    async with httpx.AsyncClient(
        timeout=timeout_s,
        follow_redirects=False,
        trust_env=False,
        transport=transport,
    ) as client:
        for _ in range(max_redirects + 1):
            validate_public_url(current, resolve_dns=resolve_dns)
            async with client.stream("GET", current, headers=headers) as resp:
                if resp.status_code in (301, 302, 303, 307, 308):
                    loc = resp.headers.get("location")
                    if not loc:
                        raise SSRFError("Redirect response missing Location header")
                    current = urljoin(current, loc)
                    continue
                if resp.status_code >= 400:
                    raise httpx.HTTPStatusError(
                        f"HTTP {resp.status_code}",
                        request=resp.request,
                        response=resp,
                    )
                content_length = resp.headers.get("content-length")
                if content_length and content_length.isdigit() and int(content_length) > max_bytes * 2:
                    raise ValueError(f"Remote content too large ({content_length} bytes)")

                chunks: list[bytes] = []
                total = 0
                truncated = False
                async for chunk in resp.aiter_bytes(chunk_size=16384):
                    if total + len(chunk) > max_bytes:
                        remaining = max_bytes - total
                        if remaining > 0:
                            chunks.append(chunk[:remaining])
                        truncated = True
                        break
                    chunks.append(chunk)
                    total += len(chunk)

                return FetchedResource(
                    final_url=str(resp.url),
                    status_code=resp.status_code,
                    content_type=(resp.headers.get("content-type") or "").lower(),
                    body=b"".join(chunks),
                    truncated=truncated,
                )

    raise SSRFError(f"Exceeded maximum redirects ({max_redirects})")
