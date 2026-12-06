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


def get(path, timeout=TIMEOUT, headers=None):
    request = urllib.request.Request(BASE + path, headers=headers or {"User-Agent": "ScrapAnime-SmokeTest/1.0"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.status, response.headers, response.read()


def check_json(path, required_key=None):
    status, headers, body = get(path)
    data = json.loads(body)
    if status != 200 or (required_key and required_key not in data):
        raise RuntimeError(f"{path}: unexpected response status/body")
    print(f"PASS {path} status={status} bytes={len(body)}")
    return data


def main():
    check_json("/health")
    search = check_json("/anime/search?query=naruto", "results")
    if not search["results"]:
        raise RuntimeError("search returned no Naruto results")
    episodes = check_json("/anime/episodes/20")
    print("PASS episodes endpoint returned JSON")

    extract = check_json("/anime/extract/20?e=1")
    streams = extract.get("streams") or []
    hls = next((item for item in streams if item.get("type") == "hls" and item.get("url")), None)
    if not hls:
        raise RuntimeError("episode extraction returned no HLS stream; cannot verify playback")
    playlist_url = hls["url"]
    if playlist_url.startswith("/"):
        playlist_url = BASE + playlist_url
    request = urllib.request.Request(playlist_url, headers={
        "User-Agent": "Mozilla/5.0",
        "Referer": hls.get("referer") or BASE + "/",
    })
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        playlist = response.read(2 * 1024 * 1024)
        if response.status != 200 or b"#EXTM3U" not in playlist[:4096]:
            raise RuntimeError("HLS playlist request did not return an M3U8 playlist")
    print(f"PASS HLS playlist status=200 bytes_read={len(playlist)}")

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
