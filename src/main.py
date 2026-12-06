from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from src.endpoints import router
from src.config import HEADERS

import httpx
import os
from urllib.parse import quote, urljoin, urlparse, urlsplit, urlunsplit
import re
import json
import asyncio

from src.proxy_security import normalize_proxy_url, resolve_public_addresses, pinned_target, is_public_proxy_url


app = FastAPI(title="Kuhi API", version="2.0")


app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in os.getenv("CORS_ALLOW_ORIGINS", "*").split(",") if origin.strip()],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


if os.path.exists("assets"):
    app.mount("/assets", StaticFiles(directory="assets"), name="assets")


app.include_router(router, prefix="/anime")


def _norm_url(url: str) -> str | None:
    return normalize_proxy_url(url)


async def _validate_public_url(url: str) -> bool:
    return await is_public_proxy_url(url)


async def _pinned_send(client: httpx.AsyncClient, url: str, headers: dict,
                       stream: bool = False) -> httpx.Response:
    normalized = _norm_url(url)
    if not normalized:
        raise ValueError("invalid proxy URL")
    parsed = urlsplit(normalized)
    addresses = await asyncio.to_thread(resolve_public_addresses, parsed.hostname or "")
    last_error = None
    for address in addresses:
        pinned_url, authority, sni = pinned_target(normalized, address)
        request_headers = {**headers, "Host": authority}
        request = client.build_request(
            "GET", pinned_url, headers=request_headers,
            extensions=({"sni_hostname": sni} if sni else {}),
        )
        try:
            response = await client.send(request, stream=stream, follow_redirects=False)
            response.extensions["proxy_original_url"] = normalized
            return response
        except httpx.HTTPError as exc:
            last_error = exc
    if last_error:
        raise last_error
    raise ValueError("proxy host has no public address")


async def _fetch_public_response(client: httpx.AsyncClient, url: str, headers: dict,
                                 max_redirects: int = 5) -> httpx.Response:
    current = url
    for hop in range(max_redirects + 1):
        response = await _pinned_send(client, current, headers)
        if response.status_code not in (301, 302, 303, 307, 308):
            return response
        location = response.headers.get("location")
        if not location:
            return response
        if hop >= max_redirects:
            await response.aclose()
            raise ValueError("too many upstream redirects")
        current = urljoin(current, location)
        await response.aclose()
    raise ValueError("too many upstream redirects")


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
    """Rewrite HLS URIs, including extensionless variant/audio playlist URLs."""
    rewritten = []
    next_uri_is_playlist = False

    def proxy_path_for(uri: str, force_playlist: bool = False) -> str:
        path = urlparse(uri).path.lower()
        return (
            "/proxy_m3u8"
            if force_playlist or path.endswith((".m3u8", ".m3u"))
            else "/proxy_segment"
        )

    for line in playlist.splitlines():
        stripped = line.strip()
        if not stripped:
            rewritten.append(line)
            continue
        if stripped.startswith("#"):
            # Variant and alternate audio/subtitle playlist URIs frequently
            # have opaque CDN paths with no .m3u8 suffix.
            force_playlist_uri = (
                stripped.startswith("#EXT-X-I-FRAME-STREAM-INF:")
                or (
                    stripped.startswith("#EXT-X-MEDIA:")
                    and re.search(r'TYPE="(?:AUDIO|SUBTITLES)"', stripped, re.IGNORECASE)
                )
            )

            def replace_uri(match):
                target = urljoin(playlist_url, match.group(1))
                proxy_path = proxy_path_for(target, force_playlist_uri)
                return 'URI="' + _proxy_url(proxy_path, target, referer) + '"'

            rewritten.append(re.sub(r'URI="([^"]+)"', replace_uri, line))
            if stripped.startswith("#EXT-X-STREAM-INF:"):
                next_uri_is_playlist = True
            continue

        absolute = urljoin(playlist_url, stripped)
        rewritten.append(
            _proxy_url(proxy_path_for(absolute, next_uri_is_playlist), absolute, referer)
        )
        next_uri_is_playlist = False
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
    if not url or not await _validate_public_url(referer):
        return Response(content='{"detail":"invalid or non-public proxy URL/referer"}',
                        status_code=400, media_type="application/json")
    try:
        headers = {**HEADERS, "Referer": referer}
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as client:
            response = await _fetch_public_response(client, url, headers)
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

        final_playlist_url = response.extensions.get("proxy_original_url", str(response.url))
        rewritten = _rewrite_playlist(playlist_text, final_playlist_url, referer)
        return Response(
            content=rewritten,
            media_type="application/vnd.apple.mpegurl",
            headers={"Cache-Control": "no-cache", "Access-Control-Allow-Origin": "*"},
        )
    except ValueError as e:
        return Response(content=json.dumps({"detail": str(e)}), status_code=400,
                        media_type="application/json")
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


async def _open_public_stream(client: httpx.AsyncClient, url: str, headers: dict,
                             max_redirects: int = 5) -> httpx.Response:
    current = url
    for hop in range(max_redirects + 1):
        response = await _pinned_send(client, current, headers, stream=True)
        if response.status_code not in (301, 302, 303, 307, 308):
            return response
        location = response.headers.get("location")
        if not location:
            return response
        await response.aclose()
        if hop >= max_redirects:
            raise ValueError("too many upstream redirects")
        current = urljoin(current, location)
    raise ValueError("too many upstream redirects")


@app.get("/proxy_segment")
async def proxy_segment(url: str, referer: str, request: Request):
    url = _norm_url(url)
    if not url or not await _validate_public_url(referer):
        return Response(content='{"detail":"invalid or non-public proxy URL/referer"}',
                        status_code=400, media_type="application/json")

    headers = {**HEADERS, "Referer": referer, "Accept-Encoding": "identity"}
    range_header = request.headers.get("range")
    if range_header:
        headers["Range"] = range_header
    if request.headers.get("if-range"):
        headers["If-Range"] = request.headers["if-range"]

    parsed = urlsplit(url)
    mirror_hosts = {
        "st1.advancedairesearchlab.xyz": "st1.habibikun.xyz",
        "st1.habibikun.xyz": "st1.advancedairesearchlab.xyz",
    }
    alternate_host = mirror_hosts.get((parsed.hostname or "").lower())
    candidates = [url]
    if alternate_host:
        netloc = parsed.netloc.replace(parsed.hostname, alternate_host, 1)
        candidates.append(urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, "")))

    client = httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=12.0), follow_redirects=False)
    response = None
    try:
        for index, candidate_url in enumerate(candidates):
            try:
                candidate_response = await _open_public_stream(client, candidate_url, headers)
                response = candidate_response
                if candidate_response.status_code < 400:
                    if index:
                        print(f"[HLS] segment mirror fallback succeeded: {alternate_host}")
                    break
                if index == 0 and len(candidates) > 1:
                    print(f"[HLS] segment mirror returned HTTP {candidate_response.status_code}; retrying alternate mirror")
                    await candidate_response.aclose()
                    response = None
            except httpx.HTTPError:
                if index == len(candidates) - 1:
                    raise
        if response is None:
            raise httpx.RequestError("all segment mirrors failed")

        status_code = response.status_code
        content_type = response.headers.get("content-type", "application/octet-stream")
        media_type = content_type.split(";")[0].strip() or "application/octet-stream"
        content_range = response.headers.get("content-range")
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

        iterator = response.aiter_bytes()
        prefix = bytearray()
        first_chunk = b""
        while len(prefix) < 256:
            try:
                chunk = await iterator.__anext__()
            except StopAsyncIteration:
                break
            if not chunk:
                continue
            if not first_chunk:
                first_chunk = chunk
            prefix.extend(chunk[:256 - len(prefix)])
            if len(first_chunk) < len(chunk):
                break

        body_prefix = bytes(prefix).lstrip().lower()
        if status_code == 200 and (
            media_type in ("text/html", "application/xhtml+xml")
            or body_prefix.startswith((b"<!doctype html", b"<html", b"<head", b"<body"))
        ):
            await response.aclose()
            await client.aclose()
            return Response(
                content='{"detail":"upstream returned an HTML challenge instead of a media segment"}',
                status_code=502, media_type="application/json",
                headers={"Cache-Control": "no-cache", "Access-Control-Allow-Origin": "*"},
            )

        # If an origin ignores a Range request, retain compatibility for small
        # segments only. Never buffer an unbounded media file in function memory.
        if status_code == 200 and range_header:
            chunks = [bytes(prefix)]
            total = len(prefix)
            async for chunk in iterator:
                total += len(chunk)
                if total > 8 * 1024 * 1024:
                    await response.aclose()
                    await client.aclose()
                    return Response(
                        content='{"detail":"upstream ignored Range and segment exceeds 8 MiB safety limit"}',
                        status_code=502, media_type="application/json",
                    )
                chunks.append(chunk)
            body = b"".join(chunks)
            status_code, body, content_range = _apply_single_byte_range(body, range_header)
            if content_range:
                response_headers["Content-Range"] = content_range
            await response.aclose()
            await client.aclose()
            return Response(content=body, status_code=status_code, media_type=media_type,
                            headers=response_headers)

        print(f"[HLS] streaming segment host={urlparse(str(response.url)).netloc} status={status_code} type={media_type}")

        async def stream_body():
            try:
                if prefix:
                    yield bytes(prefix)
                async for chunk in iterator:
                    if chunk:
                        yield chunk
            finally:
                await response.aclose()
                await client.aclose()

        return StreamingResponse(stream_body(), status_code=status_code,
                                 media_type=media_type, headers=response_headers)
    except ValueError as exc:
        if response is not None:
            await response.aclose()
        await client.aclose()
        return Response(content=json.dumps({"detail": str(exc)}), status_code=400,
                        media_type="application/json")
    except httpx.TimeoutException:
        if response is not None:
            await response.aclose()
        await client.aclose()
        return Response(content='{"detail":"upstream segment request timed out"}',
                        status_code=504, media_type="application/json")
    except httpx.HTTPError as exc:
        if response is not None:
            await response.aclose()
        await client.aclose()
        return Response(content=json.dumps({"detail": "upstream segment request failed: " + str(exc)[:180]}),
                        status_code=502, media_type="application/json")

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
let playbackTimer = null;
let activeStreamIndex = -1;
let streamCandidates = [];
let fallbackInProgress = false;
let fragmentErrors = 0;
let activeAnimeId = "";
let activeEpisode = "";
let activeAudio = "sub";
let activeProvider = "";
let excludedProviders = new Set();
let fallbackAttempts = 0;

function setStatus(text) {
    document.getElementById("status").textContent = text;
}

function clearPlayback() {
    if (playbackTimer) {
        clearTimeout(playbackTimer);
        playbackTimer = null;
    }
    if (hls) {
        hls.destroy();
        hls = null;
    }
}

function showEmbed(url) {
    const video = document.getElementById("video");
    const frame = document.getElementById("embedPlayer");
    clearPlayback();
    video.pause();
    video.removeAttribute("src");
    video.load();
    video.style.display = "none";
    frame.src = url;
    frame.style.display = "block";
    setStatus("HLS failed before playback. Switched to provider's embedded player.");
}

async function tryNextStream(reason) {
    if (fallbackInProgress) return;
    fallbackInProgress = true;
    clearPlayback();

    // First try another direct source returned by the same provider.
    for (let i = activeStreamIndex + 1; i < streamCandidates.length; i++) {
        const candidate = streamCandidates[i];
        if (candidate && candidate.url && candidate.type !== "embed") {
            activeStreamIndex = i;
            fallbackInProgress = false;
            startStream(candidate);
            return;
        }
    }

    if (activeProvider) excludedProviders.add(activeProvider);

    // The original extraction response may contain only one provider. Request
    // fresh streams while excluding failed providers so the race selects a
    // different catalogue instead of returning the same broken manifest.
    if (fallbackAttempts < 2 && activeAnimeId && activeEpisode && activeProvider) {
        fallbackAttempts += 1;
        const excluded = Array.from(excludedProviders).join(",");
        setStatus("Playback failed (" + reason + "). Trying another server...");
        try {
            const endpoint = "/anime/extract/" + encodeURIComponent(activeAnimeId)
                + "?e=" + encodeURIComponent(activeEpisode)
                + "&type=" + encodeURIComponent(activeAudio)
                + "&exclude=" + encodeURIComponent(excluded);
            const response = await fetch(endpoint);
            const data = await response.json();
            const alternatives = Array.isArray(data.streams) ? data.streams : [];
            const nextProvider = String(data.provider || "").toLowerCase();
            if (response.ok && alternatives.length && nextProvider && !excludedProviders.has(nextProvider)) {
                activeProvider = nextProvider;
                streamCandidates = alternatives.map(item => ({...item, providerName: nextProvider}));
                activeStreamIndex = 0;
                fallbackInProgress = false;
                startStream(streamCandidates[0]);
                setStatus("Switched to " + nextProvider + ". Checking playback...");
                return;
            }
            if (nextProvider) excludedProviders.add(nextProvider);
            console.warn("No alternate provider stream:", data.detail || response.status);
        } catch (error) {
            console.warn("Alternate provider request failed:", error);
        }
    }

    const embed = (streamCandidates.find(s => s && s.type === "embed" && s.embed)
        || streamCandidates.find(s => s && s.embed) || {}).embed;
    if (embed) {
        fallbackInProgress = false;
        showEmbed(embed);
        return;
    }
    fallbackInProgress = false;
    setStatus("Playback failed: " + reason + ". No alternate provider returned a playable source.");
}

function startStream(stream) {
    const video = document.getElementById("video");
    const frame = document.getElementById("embedPlayer");
    const url = String(stream.url || "");
    const kind = String(stream.type || "").toLowerCase();
    const referer = stream.referer || "https://www.animegg.org/";

    fallbackInProgress = false;
    fragmentErrors = 0;
    clearPlayback();
    frame.style.display = "none";
    frame.removeAttribute("src");
    video.style.display = "block";
    video.pause();
    video.removeAttribute("src");
    video.load();

    if (kind === "embed") {
        video.style.display = "none";
        frame.src = url;
        frame.style.display = "block";
        setStatus("Embedded player loaded. Press play inside the player.");
        return;
    }

    if (kind === "hls" || url.toLowerCase().includes(".m3u8")) {
        const proxyUrl = "/proxy_m3u8?url=" + encodeURIComponent(url)
            + "&referer=" + encodeURIComponent(referer);

        if (window.Hls && Hls.isSupported()) {
            const instance = new Hls({
                enableWorker: true,
                maxBufferLength: 20,
                maxMaxBufferLength: 40,
                manifestLoadingMaxRetry: 2,
                levelLoadingMaxRetry: 2,
                fragLoadingMaxRetry: 2,
                fragLoadingRetryDelay: 500,
                fragLoadingMaxRetryTimeout: 4000
            });
            hls = instance;
            instance.attachMedia(video);
            instance.loadSource(proxyUrl);

            instance.on(Hls.Events.MANIFEST_PARSED, function() {
                setStatus("Playlist loaded. Waiting for video data...");
                playbackTimer = setTimeout(function() {
                    if (video.readyState < 2) {
                        tryNextStream("no video frame received within 15 seconds");
                    }
                }, 25000);
            });
            instance.on(Hls.Events.FRAG_LOADED, function() {
                setStatus("Video segments received. Waiting for playback...");
            });
            instance.on(Hls.Events.ERROR, function(event, data) {
                console.error("HLS playback diagnostic:", {
                    type: data && data.type,
                    details: data && data.details,
                    fatal: data && data.fatal,
                    responseCode: data && data.response && data.response.code,
                    url: data && data.frag && data.frag.url
                });
                if (data && data.details === Hls.ErrorDetails.FRAG_LOAD_ERROR) {
                    fragmentErrors += 1;
                }
                if (data && data.fatal) {
                    if (data.type === Hls.ErrorTypes.MEDIA_ERROR) {
                        instance.recoverMediaError();
                    } else {
                        tryNextStream((data.details || data.type || "fatal HLS error"));
                    }
                } else if (fragmentErrors >= 3) {
                    tryNextStream("repeated fragment load errors");
                }
            });
        } else if (video.canPlayType("application/vnd.apple.mpegurl")) {
            video.src = proxyUrl;
            playbackTimer = setTimeout(function() {
                if (video.readyState < 2) {
                    tryNextStream("native HLS did not start");
                }
            }, 25000);
        } else {
            tryNextStream("HLS is not supported by this browser");
        }
        return;
    }

    if (kind === "mp4" || url.toLowerCase().includes(".mp4")) {
        video.src = "/proxy_segment?url=" + encodeURIComponent(url)
            + "&referer=" + encodeURIComponent(referer);
        video.load();
        setStatus("MP4 source loaded. Waiting for playback...");
        return;
    }

    tryNextStream("unsupported stream type: " + kind);
}

document.addEventListener("DOMContentLoaded", function() {
    const video = document.getElementById("video");
    video.addEventListener("playing", function() {
        if (playbackTimer) {
            clearTimeout(playbackTimer);
            playbackTimer = null;
        }
        setStatus("Playing successfully.");
    });
    video.addEventListener("error", function() {
        const error = video.error;
        const code = error ? error.code : "unknown";
        tryNextStream("HTML video error " + code);
    });
});

async function loadStream() {
    const animeId = document.getElementById("animeId").value.trim();
    const episode = document.getElementById("episode").value.trim();
    const type = document.getElementById("type").value;
    const output = document.getElementById("output");

    if (!animeId || !episode || Number(episode) < 1) {
        setStatus("Enter a valid AniList ID and episode number.");
        return;
    }

    clearPlayback();
    activeStreamIndex = -1;
    streamCandidates = [];
    fallbackInProgress = false;
    activeAnimeId = animeId;
    activeEpisode = episode;
    activeAudio = type;
    activeProvider = "";
    excludedProviders = new Set();
    fallbackAttempts = 0;
    document.getElementById("video").style.display = "block";
    document.getElementById("embedPlayer").style.display = "none";
    document.getElementById("embedPlayer").removeAttribute("src");
    output.textContent = "";
    setStatus("Extracting streams...");

    try {
        const response = await fetch("/anime/extract/" + encodeURIComponent(animeId)
            + "?e=" + encodeURIComponent(episode) + "&type=" + encodeURIComponent(type));
        const data = await response.json();
        output.textContent = JSON.stringify(data, null, 2);

        if (!response.ok) {
            setStatus("Extraction failed (" + response.status + "): "
                + (data.detail || "No stream returned."));
            return;
        }

        const streams = Array.isArray(data.streams) ? data.streams : [];
        if (!streams.length) {
            setStatus("No streams found for this episode/audio.");
            return;
        }

        // Try direct media first, then the same provider's embed, then other servers.
        activeProvider = String(data.provider || "").toLowerCase();
        const selected = streams.find(s => s && s.isActive) || streams[0];
        streamCandidates = [
            selected,
            ...streams.filter(s => s !== selected && s && s.type !== "embed"),
            ...streams.filter(s => s && s.type === "embed")
        ].map(item => ({...item, providerName: activeProvider}));
        activeStreamIndex = 0;
        startStream(streamCandidates[0]);
    } catch (error) {
        console.error(error);
        setStatus("Request failed: " + (error.message || "network error"));
    }
}
</script>

</body>
</html>
"""
    )


@app.get("/health")
async def health():
    """Return a provider-independent JSON liveness response."""
    return {
        "status": "ok",
        "service": "Kuhi API",
        "version": app.version,
    }
