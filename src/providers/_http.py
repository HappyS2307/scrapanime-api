import asyncio
import json
import httpx

try:
    # Cloudflare Workers native Fetch works in the Python/Pyodide runtime where
    # httpx socket transport can fail to connect to provider websites.
    from workers import fetch as workers_fetch
except Exception:
    workers_fetch = None

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

HTML_HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


async def _get_response_text(url: str, headers: dict, timeout: float) -> tuple[int, str]:
    if workers_fetch is not None:
        async def _native_fetch():
            response = await workers_fetch(url, method="GET", headers=headers)
            return int(response.status), await response.text()
        try:
            return await asyncio.wait_for(_native_fetch(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise TimeoutError(f"HTTP request timed out after {timeout}s: {url}") from exc
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        response = await client.get(url, headers=headers)
    return response.status_code, response.text


async def fetch_text(url: str, headers: dict | None = None, timeout: float = 20.0) -> str:
    h = dict(HTML_HEADERS)
    if headers:
        h.update(headers)
    status, body = await _get_response_text(url, h, timeout)
    if status != 200:
        raise RuntimeError(f"HTTP {status} fetching {url}: {' '.join(body.split())[:160]}")
    return body


async def fetch_json(url: str, headers: dict | None = None, timeout: float = 20.0):
    h = {"User-Agent": UA, "Accept": "application/json"}
    if headers:
        h.update(headers)
    status, body = await _get_response_text(url, h, timeout)
    if status != 200:
        raise RuntimeError(f"HTTP {status} fetching {url}: {' '.join(body.split())[:160]}")
    try:
        return json.loads(body)
    except Exception as exc:
        raise RuntimeError(f"Invalid JSON fetching {url}: {type(exc).__name__}") from exc
