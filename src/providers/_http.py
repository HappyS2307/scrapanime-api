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


class _NativeHeaders:
    def __init__(self, values=None):
        self._values = {str(k).lower(): str(v) for k, v in (values or {}).items()}

    def get(self, name, default=None):
        return self._values.get(str(name).lower(), default)

    def get_list(self, name):
        value = self.get(name)
        return [value] if value else []

    def items(self):
        return self._values.items()


class _NativeCookies:
    def __init__(self, headers):
        self._cookies = {}
        raw = headers.get("set-cookie", "")
        for part in raw.split(","):
            pair = part.split(";", 1)[0].strip()
            if "=" in pair:
                key, value = pair.split("=", 1)
                self._cookies[key.strip()] = value.strip()

    def get(self, name, default=None):
        return self._cookies.get(name, default)


class _NativeResponse:
    def __init__(self, status, text, headers, url):
        self.status_code = int(status)
        self.status = self.status_code
        self.text = text or ""
        self.content = self.text.encode("utf-8")
        self.headers = _NativeHeaders(headers)
        self.cookies = _NativeCookies(self.headers)
        self.url = url

    def json(self):
        return json.loads(self.text)


async def fetch_response(url: str, method: str = "GET", headers: dict | None = None,
                         json_body=None, body=None, timeout: float = 20.0):
    """Small httpx-compatible response wrapper backed by Workers native fetch."""
    if workers_fetch is None:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            if json_body is not None:
                return await client.request(method, url, headers=headers, json=json_body)
            return await client.request(method, url, headers=headers, content=body)

    request_headers = dict(headers or {})
    request_body = body
    if json_body is not None:
        request_headers.setdefault("Content-Type", "application/json")
        request_body = json.dumps(json_body, separators=(",", ":"))

    async def _request():
        response = await workers_fetch(url, method=method.upper(), headers=request_headers,
                                      body=request_body if method.upper() not in ("GET", "HEAD") else None)
        text = "" if method.upper() == "HEAD" else await response.text()
        response_headers = {}
        try:
            response_headers = dict(response.headers.items())
        except Exception:
            for key in ("set-cookie", "content-type", "location"):
                value = response.headers.get(key)
                if value:
                    response_headers[key] = value
        return _NativeResponse(response.status, text, response_headers, url)

    try:
        return await asyncio.wait_for(_request(), timeout=timeout)
    except asyncio.TimeoutError as exc:
        raise TimeoutError(f"HTTP request timed out after {timeout}s: {url}") from exc
    except Exception as exc:
        def _detail(error):
            nested = getattr(error, "exceptions", None)
            if nested:
                return "; ".join(_detail(item) for item in nested[:3])
            return f"{type(error).__name__}: {str(error)[:160]}"
        raise RuntimeError(f"Workers fetch failed for {url}: {_detail(exc)}") from exc
