import concurrent.futures
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ["API_BASE"].rstrip("/")
TIMEOUT = 45
DEFAULT_HEADERS = {"User-Agent": "ScrapAnime-SmokeTest/1.0"}
BYPASS_SECRET = os.environ.get("VERCEL_AUTOMATION_BYPASS_SECRET", "").strip()
if BYPASS_SECRET:
    DEFAULT_HEADERS["x-vercel-protection-bypass"] = BYPASS_SECRET


def get(path, timeout=TIMEOUT, headers=None):
    request = urllib.request.Request(BASE + path, headers={**DEFAULT_HEADERS, **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read()


def check_json(path, required_key=None):
    status, headers, body = get(path)
    content_type = headers.get("Content-Type", "")
    if status != 200:
        raise RuntimeError(f"{path}: HTTP {status}; content-type={content_type}; body={body[:300]!r}")
    try:
        data = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            f"{path}: expected JSON, got content-type={content_type}; body={body[:300]!r}"
        ) from exc
    if required_key and required_key not in data:
        raise RuntimeError(f"{path}: missing key {required_key!r}; keys={list(data) if isinstance(data, dict) else type(data).__name__}")
    print(f"PASS {path} status={status} bytes={len(body)}")
    return data


def main():
    health = check_json("/health", "status")
    if health.get("status") != "ok":
        raise RuntimeError(f"/health returned unexpected payload: {health!r}")
    search = check_json("/anime/search?query=naruto", "results")
    if not search["results"]:
        raise RuntimeError("search returned no Naruto results")
    episodes = check_json("/anime/episodes/20")
    print("PASS episodes endpoint returned JSON")

    extract = check_json("/anime/extract/20?e=1")
    streams = extract.get("streams") or []
    # Providers use both "hls" and "m3u8" for the same playlist format.
    # Normalize type casing and accept a playlist URL as a reliable fallback
    # because some adapters omit or mislabel the stream type.
    hls = next((
        item for item in streams
        if isinstance(item, dict)
        and item.get("url")
        and (
            str(item.get("type") or "").strip().lower() in ("hls", "m3u8")
            or urllib.parse.urlsplit(str(item.get("url"))).path.lower().endswith((".m3u8", ".m3u"))
        )
    ), None)
    if not hls:
        embeds = [
            item for item in streams
            if isinstance(item, dict) and str(item.get("type") or "").strip().lower() == "embed"
            and str(item.get("url") or item.get("embed") or "").startswith(("https://", "http://"))
        ]
        if not embeds:
            stream_types = [
                {"type": item.get("type"), "server": item.get("server")}
                for item in streams if isinstance(item, dict)
            ]
            raise RuntimeError(
                "episode extraction returned neither HLS nor a usable embed; "
                f"provider={extract.get('provider')!r}; "
                f"stream_count={len(streams)}; stream_types={stream_types[:12]!r}"
            )
        print(
            f"SKIP HLS segment probe: provider {extract.get('provider')!r} "
            f"returned {len(embeds)} valid embed source(s), but no HLS playlist"
        )
    else:
        referer = hls.get("referer") or BASE + "/"
        proxy_query = urllib.parse.urlencode({"url": hls["url"], "referer": referer})
        playlist_path = "/proxy_m3u8?" + proxy_query

        # Follow up to three nested HLS playlists until a media segment is found.
        segment_path = None
        for depth in range(3):
            status, headers, body = get(playlist_path)
            if status != 200 or b"#EXTM3U" not in body[:4096]:
                raise RuntimeError(
                    f"proxied HLS playlist failed at depth {depth}: status={status}; "
                    f"content-type={headers.get('Content-Type', '')}; body={body[:240]!r}"
                )
            lines = [line.strip() for line in body.decode("utf-8", "replace").splitlines() if line.strip()]
            candidates = [line for line in lines if not line.startswith("#")]
            if not candidates:
                raise RuntimeError("HLS playlist contains no child playlist or media segment")
            if any(line.startswith("#EXTINF") for line in lines):
                segment_path = candidates[0]
                break
            playlist_path = candidates[0] if candidates[0].startswith("/") else "/" + candidates[0]

        if not segment_path:
            raise RuntimeError("could not find a media segment in nested HLS playlists")
        parsed_segment = urllib.parse.urlsplit(segment_path)
        if parsed_segment.path != "/proxy_segment":
            raise RuntimeError(f"expected rewritten /proxy_segment URL, got {parsed_segment.path}")
        segment_url = BASE + segment_path if segment_path.startswith("/") else segment_path
        status, headers, sample = get(segment_path, headers={
            "User-Agent": "Mozilla/5.0",
            "Range": "bytes=0-65535",
        })
        if status not in (200, 206) or not sample:
            raise RuntimeError(f"proxied HLS segment failed: status={status}, bytes={len(sample)}")
        print(f"PASS HLS playlist chain and first proxied segment status={status} bytes={len(sample)}")

        # Lightweight burst against a metadata route; deliberately avoids
        # concurrent video extraction or large media downloads.
        def probe(_):
            status, _, body = get("/anime/providers/status", timeout=TIMEOUT)
            if status != 200:
                raise RuntimeError(f"provider status returned {status}")
            json.loads(body)
            return len(body)

        started = time.monotonic()
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            sizes = list(pool.map(probe, range(5)))
        print(f"PASS 5-way metadata burst elapsed={time.monotonic()-started:.2f}s sizes={sizes}")


    if __name__ == "__main__":
        try:
            main()
        except Exception as exc:
            print(f"SMOKE TEST FAILED: {exc}", file=sys.stderr)
            raise
