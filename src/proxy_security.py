"""Validation helpers for URLs accepted by the public media proxy."""
import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit


def _is_public_host(host: str) -> bool:
    host = (host or "").rstrip(".").lower()
    if not host or host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        return False
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            addresses = [
                ipaddress.ip_address(item[4][0])
                for item in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
            ]
        except (OSError, ValueError):
            return False
    return bool(addresses) and all(address.is_global for address in addresses)


def normalize_proxy_url(url: str) -> str | None:
    value = (url or "").strip()
    if value.startswith("//"):
        value = "https:" + value
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return None
        if parsed.username or parsed.password or parsed.fragment:
            return None
        if parsed.port not in (None, 80, 443):
            return None
        return value
    except ValueError:
        return None


async def is_public_proxy_url(url: str) -> bool:
    normalized = normalize_proxy_url(url)
    if not normalized:
        return False
    try:
        return await asyncio.to_thread(_is_public_host, urlsplit(normalized).hostname or "")
    except Exception:
        return False
