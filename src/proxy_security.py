"""URL validation and DNS-pinned request helpers for the public media proxy."""
import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit, urlunsplit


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


def resolve_public_addresses(host: str) -> list[str]:
    """Resolve once and reject the entire answer if any address is non-public."""
    host = (host or "").rstrip(".").lower()
    if not host or host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise ValueError("proxy host is not public")
    try:
        addresses = [str(ipaddress.ip_address(host))]
    except ValueError:
        try:
            records = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
            addresses = list(dict.fromkeys(str(ipaddress.ip_address(item[4][0])) for item in records))
        except (OSError, ValueError) as exc:
            raise ValueError("proxy host could not be resolved") from exc
    if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
        raise ValueError("proxy host must resolve only to public IP addresses")
    return addresses


async def is_public_proxy_url(url: str) -> bool:
    normalized = normalize_proxy_url(url)
    if not normalized:
        return False
    try:
        await asyncio.to_thread(resolve_public_addresses, urlsplit(normalized).hostname or "")
        return True
    except (OSError, ValueError):
        return False


def pinned_target(url: str, address: str) -> tuple[str, str, bytes | None]:
    """Return an IP-literal URL, original Host authority, and TLS SNI hostname."""
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    ip = ipaddress.ip_address(address)
    netloc = f"[{ip.compressed}]" if ip.version == 6 else ip.compressed
    if parsed.port is not None:
        netloc += f":{parsed.port}"
    authority = host
    if parsed.port is not None:
        authority += f":{parsed.port}"
    target = urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, ""))
    return target, authority, host.encode("ascii") if parsed.scheme == "https" else None
