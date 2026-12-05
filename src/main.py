from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from src.endpoints import router
from src.config import HEADERS

import httpx
import os
from urllib.parse import quote, urljoin, urlparse, urlsplit, urlunsplit
import re
import json


app = FastAPI(title="Kuhi API", version="2.0")


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


if os.path.exists("assets"):
    app.mount("/assets", StaticFiles(directory="assets"), name="assets")


app.include_router(router, prefix="/anime")


def _norm_url(url: str) -> str | None:
    url = (url or "").strip()

    if url.startswith("//"):
        return "https:" + url

    if url.startswith("http://") or url.startswith("https://"):
        return url

    return None


def _proxy_url(path: str, target: str, referer: str) -> str:
    return (
        path
        + "?url="
        + quote(target, safe="")
        + "&referer="
        + quote(referer, safe="")
    )


def _normalize_hls_playlist(body: str) -> str | None:
    """Remove a UTF-8 BOM/leading whitespace and reject non-HLS responses."""
    normalized = (body or "").lstrip("\ufeff\u200b \t\r\n")
    if not normalized.startswith("#EXTM3U"):
        return None
    return normalized


def _rewrite_playlist(playlist: str, playlist_url: str, referer: str) -> str:
    """Rewrite every URI in an HLS playlist against the final playlist URL."""
    rewritten = []
    for line in playlist.splitlines():
        stripped = line.strip()
        if not stripped:
            rewritten.append(line)
            continue
        if stripped.startswith("#"):
            def replace_uri(match):
                target = urljoin(playlist_url, match.group(1))
                target_path = urlparse(target).path.lower()
                proxy_path = "/proxy_m3u8" if target_path.endswith((".m3u8", ".m3u")) else "/proxy_segment"
                return 'URI="' + _proxy_url(proxy_path, target, referer) + '"'
            rewritten.append(re.sub(r'URI="([^"]+)"', replace_uri, line))
            continue
        absolute = urljoin(playlist_url, stripped)
        path = urlparse(absolute).path.lower()
        proxy_path = "/proxy_m3u8" if path.endswith((".m3u8", ".m3u")) else "/proxy_segment"
        rewritten.append(_proxy_url(proxy_path, absolute, referer))
    return "\n".join(rewritten) + "\n"


def _apply_single_byte_range(body: bytes, range_header: str | None):
    """Satisfy a single byte-range request if the origin ignores Range."""
    if not range_header:
        return 200, body, None
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip(), re.IGNORECASE)
    if not match or "," in range_header:
        return 200, body, None

    total = len(body)
    first, last = match.groups()
    if not first and not last:
        return 200, body, None
    if total == 0:
        return 416, b"", f"bytes */{total}"

    if not first:
        suffix = int(last)
        if suffix <= 0:
            return 416, b"", f"bytes */{total}"
        start, end = max(0, total - suffix), total - 1
    else:
        start = int(first)
        end = int(last) if last else total - 1
        if start >= total or end < start:
            return 416, b"", f"bytes */{total}"
        end = min(end, total - 1)

    return 206, body[start:end + 1], f"bytes {start}-{end}/{total}"


@app.get("/proxy_m3u8")
async def proxy_m3u8(url: str, referer: str):
    url = _norm_url(url)
    if not url:
        return Response(
            content='{"detail":"bad proxy url"}',
            status_code=400,
            media_type="application/json",
        )
    try:
        headers = {**HEADERS, "Referer": referer}
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            response = await client.get(url, headers=headers)
        content_type = response.headers.get("content-type", "").split(";")[0].lower()
        if response.status_code >= 400:
            return Response(
                content=response.content,
                status_code=response.status_code,
                media_type=content_type or "text/plain",
                headers={"Cache-Control": "no-cache", "Access-Control-Allow-Origin": "*"},
            )

        playlist_text = _normalize_hls_playlist(response.text)
        if playlist_text is None:
            preview = response.text[:180].replace("\\r", " ").replace("\\n", " ")
            upstream_host = urlparse(str(response.url)).netloc
            print(
                "[HLS] Rejected non-playlist response "
                f"from {upstream_host}; content-type={content_type or 'unknown'}; "
                f"preview={preview!r}"
            )
            return Response(
                content=json.dumps({
                    "detail": "Upstream returned HTTP success but not a valid HLS playlist.",
                    "upstream_status": response.status_code,
                    "upstream_content_type": content_type or "unknown",
                    "upstream_host": upstream_host,
                    "body_preview": preview,
                }),
                status_code=502,
                media_type="application/json",
                headers={"Cache-Control": "no-cache", "Access-Control-Allow-Origin": "*"},
            )

        final_playlist_url = str(response.url)
        rewritten = _rewrite_playlist(playlist_text, final_playlist_url, referer)
        return Response(
            content=rewritten,
            media_type="application/vnd.apple.mpegurl",
            headers={"Cache-Control": "no-cache", "Access-Control-Allow-Origin": "*"},
        )
    except httpx.TimeoutException:
        return Response(
            content='{"detail":"upstream playlist request timed out"}',
            status_code=504,
            media_type="application/json",
        )
    except httpx.HTTPError as e:
        return Response(
            content='{"detail":"upstream playlist request failed: '
            + str(e).replace('"', "'") + '"}',
            status_code=502,
            media_type="application/json",
        )


@app.get("/proxy_segment")
async def proxy_segment(url: str, referer: str, request: Request):
    url = _norm_url(url)
    if not url:
        return Response(
            content='{"detail":"bad proxy url"}',
            status_code=400,
            media_type="application/json",
        )
    try:
        headers = {**HEADERS, "Referer": referer, "Accept-Encoding": "identity"}
        range_header = request.headers.get("range")
        if range_header:
            headers["Range"] = range_header
        if request.headers.get("if-range"):
            headers["If-Range"] = request.headers["if-range"]

        # KAA's HLS playlists can reference two interchangeable segment
        # mirrors. One mirror is intermittently blocked (HTTP 403) while the
        # other serves the same path. Retry only this observed host pair.
        parsed = urlsplit(url)
        mirror_hosts = {
            "st1.advancedairesearchlab.xyz": "st1.habibikun.xyz",
            "st1.habibikun.xyz": "st1.advancedairesearchlab.xyz",
        }
        alternate_host = mirror_hosts.get((parsed.hostname or "").lower())
        candidates = [url]
        if alternate_host:
            netloc = parsed.netloc.replace(parsed.hostname, alternate_host, 1)
            candidates.append(urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment)))

        response = None
        last_error = None
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as client:
            for index, candidate_url in enumerate(candidates):
                try:
                    candidate_response = await client.get(candidate_url, headers=headers)
                    response = candidate_response
                    if candidate_response.status_code < 400:
                        if index:
                            print(f"[HLS] segment mirror fallback succeeded: {alternate_host}")
                        break
                    if index == 0 and len(candidates) > 1:
                        print(
                            f"[HLS] segment mirror returned HTTP {candidate_response.status_code}; "
                            f"retrying alternate mirror"
                        )
                except httpx.HTTPError as exc:
                    last_error = exc
                    if index == len(candidates) - 1:
                        raise
        if response is None:
            raise last_error or httpx.RequestError("segment request failed")

        body = response.content
        status_code = response.status_code
        content_range = response.headers.get("content-range")
        # Some media origins ignore Range and return HTTP 200 with the full
        # resource. Slice it locally so hls.js receives the requested fragment.
        if status_code == 200 and range_header:
            status_code, body, content_range = _apply_single_byte_range(
                body, range_header
            )

        content_type = response.headers.get("content-type", "application/octet-stream")
        media_type = content_type.split(";")[0].strip() or "application/octet-stream"
        response_headers = {
            "Cache-Control": "no-cache",
            "Access-Control-Allow-Origin": "*",
            "Accept-Ranges": response.headers.get("accept-ranges", "bytes"),
        }
        if content_range:
            response_headers["Content-Range"] = content_range
        for header in ("ETag", "Last-Modified"):
            if header in response.headers:
                response_headers[header] = response.headers[header]
        return Response(
            content=body,
            status_code=status_code,
            media_type=media_type,
            headers=response_headers,
        )
    except httpx.TimeoutException:
        return Response(
            content='{"detail":"upstream segment request timed out"}',
            status_code=504,
            media_type="application/json",
        )
    except httpx.HTTPError as e:
        return Response(
            content='{"detail":"upstream segment request failed: '
            + str(e).replace('"', "'") + '"}',
            status_code=502,
            media_type="application/json",
        )

@app.get("/", response_class=HTMLResponse)
async def home():
    return HTMLResponse(
        content="""
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Kuhi API</title>
<script src="https://cdn.jsdelivr.net/npm/hls.js@latest"></script>
<style>
* { box-sizing: border-box; }
body {
    margin: 0;
    padding: 0;
    background: #0b0b0f;
    color: #fff;
    font-family: Arial, Helvetica, sans-serif;
}
.container {
    max-width: 1100px;
    margin: auto;
    padding: 30px 20px;
}
.hero {
    text-align: center;
    padding: 50px 20px 30px;
}
.hero h1 {
    font-size: 42px;
    margin-bottom: 10px;
}
.hero p {
    color: #aaa;
    font-size: 16px;
}
.card {
    background: #15151c;
    border-radius: 14px;
    padding: 20px;
    margin-top: 25px;
    border: 1px solid #252530;
}
.card h2 { margin-top: 0; }
input, select, button {
    width: 100%;
    padding: 13px;
    margin-top: 10px;
    border-radius: 8px;
    border: 1px solid #333;
    background: #0f0f14;
    color: #fff;
}
button {
    cursor: pointer;
    background: #252530;
}
button:hover { background: #33333f; }
video, iframe.player-frame {
    width: 100%;
    height: auto;
    aspect-ratio: 16 / 9;
    max-height: 650px;
    margin-top: 20px;
    background: #000;
    border: 0;
    border-radius: 10px;
}
iframe.player-frame { display: none; }
pre {
    white-space: pre-wrap;
    word-break: break-word;
    background: #09090d;
    padding: 15px;
    border-radius: 8px;
    overflow-x: auto;
}
.status {
    margin-top: 12px;
    color: #aaa;
}
</style>
</head>

<body>
<div class="container">

<div class="hero">
<h1>Kuhi API</h1>
<p>Anime metadata, episodes, streaming extraction and proxy API.</p>
</div>

<div class="card">
<h2>Anime Stream Test</h2>

<input id="animeId" type="number" value="21" placeholder="AniList ID">
<input id="episode" type="number" value="1" min="1" placeholder="Episode">

<select id="type">
<option value="sub">SUB</option>
<option value="dub">DUB</option>
</select>

<button onclick="loadStream()">Load Stream</button>

<div id="status" class="status">Ready.</div>

<video id="video" controls playsinline></video>
<iframe
    id="embedPlayer"
    class="player-frame"
    title="Anime episode embed player"
    allow="autoplay; fullscreen; encrypted-media; picture-in-picture"
    allowfullscreen
    loading="lazy"
    referrerpolicy="strict-origin-when-cross-origin"
></iframe>

<pre id="output"></pre>
</div>

</div>

<script>
let hls = null;

function setStatus(text) {
    document.getElementById("status").textContent = text;
}

async function loadStream() {
    const animeId = document.getElementById("animeId").value;
    const episode = document.getElementById("episode").value;
    const type = document.getElementById("type").value;

    const video = document.getElementById("video");
    const embedPlayer = document.getElementById("embedPlayer");
    const output = document.getElementById("output");

    setStatus("Extracting stream...");
    output.textContent = "";

    if (hls) {
        hls.destroy();
        hls = null;
    }

    video.style.display = "block";
    embedPlayer.style.display = "none";
    embedPlayer.removeAttribute("src");
    video.removeAttribute("src");
    video.load();

    try {
        const response = await fetch(
            "/anime/extract/"
            + animeId
            + "?e="
            + episode
            + "&type="
            + type
        );

        const data = await response.json();

        output.textContent = JSON.stringify(data, null, 2);

        if (!data.streams || data.streams.length === 0) {
            setStatus("No streams found.");
            return;
        }

        let stream = data.streams.find(s => s.isActive);

        if (!stream) {
            stream = data.streams.find(s => s.type === "hls");
        }

        if (!stream) {
            stream = data.streams.find(s => s.type === "mp4");
        }

        if (!stream) {
            stream = data.streams[0];
        }

        if (!stream.url) {
            setStatus("Stream URL missing.");
            return;
        }

        const streamUrl = stream.url;
        const referer = stream.referer || "https://www.animegg.org/";

        if (
            stream.type === "hls"
            || streamUrl.toLowerCase().includes(".m3u8")
        ) {
            const proxyUrl =
                "/proxy_m3u8?url="
                + encodeURIComponent(streamUrl)
                + "&referer="
                + encodeURIComponent(referer);

            if (Hls.isSupported()) {
                hls = new Hls();

                hls.loadSource(proxyUrl);
                hls.attachMedia(video);

                hls.on(
                    Hls.Events.MANIFEST_PARSED,
                    function() {
                        setStatus("HLS stream ready.");
                    }
                );

                hls.on(
                    Hls.Events.ERROR,
                    function(event, data) {
                        console.error("HLS error:", data);
                        const detail = data && data.details ? data.details : "unknown";
                        const responseCode = data && data.response && data.response.code
                            ? " (HTTP " + data.response.code + ")"
                            : "";
                        setStatus("HLS error: " + detail + responseCode);
                        if (data && data.fatal) {
                            if (data.type === Hls.ErrorTypes.NETWORK_ERROR) {
                                hls.startLoad();
                            } else if (data.type === Hls.ErrorTypes.MEDIA_ERROR) {
                                hls.recoverMediaError();
                            } else {
                                hls.destroy();
                                hls = null;
                            }
                        }
                    }
                );
            } else if (
                video.canPlayType(
                    "application/vnd.apple.mpegurl"
                )
            ) {
                video.src = proxyUrl;
                setStatus("HLS stream ready.");
            }

            return;
        }

        if (
            stream.type === "mp4"
            || streamUrl.toLowerCase().includes(".mp4")
        ) {
            const proxyUrl =
                "/proxy_segment?url="
                + encodeURIComponent(streamUrl)
                + "&referer="
                + encodeURIComponent(referer);

            video.src = proxyUrl;
            video.load();

            setStatus("MP4 stream ready.");
            return;
        }

        if (stream.type === "embed") {
            // Embed providers expose their own player page, not a raw media file.
            // Render it in an iframe instead of assigning it to the HTML5 video element.
            video.pause();
            video.removeAttribute("src");
            video.load();
            video.style.display = "none";

            embedPlayer.src = streamUrl;
            embedPlayer.style.display = "block";

            setStatus("Embed player loaded. Use the controls inside the player.");
            return;
        }

        setStatus(
            "Unsupported stream type: " + stream.type
        );

    } catch (error) {
        console.error(error);
        setStatus("Failed to load stream.");
    }
}
</script>

</body>
</html>
"""
    )


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "service": "Kuhi API",
    }
