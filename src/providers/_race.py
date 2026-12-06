import asyncio
import importlib
import time

from src.providers._media import build_ctx

RANKING = [
    "anineko", "anizone", "anikoto", "aniwaves",
    "kaa", "anibd", "animegg", "mkissa", "animeonsen", "reanime",
]

WATCH_TIMEOUT = 22.0
EPISODES_TIMEOUT = 25.0
WATCH_CACHE_TTL = 45.0

_latency: dict = {}
_ep_latency: dict = {}
_failures: dict = {}
_watch_cache: dict = {}


def _load(name):
    try:
        return importlib.import_module(f"src.providers.{name}")
    except Exception as e:
        print(f"[RACE] provider {name} unavailable: {e}")
        return None


def providers():
    mods = []
    for name in RANKING:
        mod = _load(name)
        if mod is not None:
            mods.append((name, mod))
    return mods


def record_latency(name: str, seconds: float, ok: bool, kind: str = "watch"):
    table = _latency if kind == "watch" else _ep_latency
    if ok:
        prev = table.get(name)
        table[name] = seconds if prev is None else round(0.7 * prev + 0.3 * seconds, 3)
        _failures[name] = 0
    else:
        _failures[name] = _failures.get(name, 0) + 1


def default_provider():
    if not _latency:
        # Anikoto is the currently verified low-fanout provider for extraction.
        return "anikoto"
    return sorted(_latency.items(), key=lambda kv: kv[1])[0][0]


def latency_table() -> dict:
    return {name: {"avg_seconds": _latency.get(name),
                   "episodes_seconds": _ep_latency.get(name),
                   "failures": _failures.get(name, 0)}
            for name in RANKING}


def _usable_streams(streams: list | None) -> list:
    """Keep actual player sources and reject download shortlinks."""
    usable = []
    for stream in streams or []:
        if not isinstance(stream, dict):
            continue
        url = str(stream.get("url") or "").strip()
        kind = str(stream.get("type") or "").lower()
        server = str(stream.get("server") or "").lower()
        if not url:
            continue
        try:
            from urllib.parse import urlparse
            host = (urlparse(url).hostname or "").lower()
        except Exception:
            host = ""
        # Anikoto's Kiwi entries are Pahe shortlinks, not media streams.
        if "kiwi" in server or host.endswith("nekostream.site"):
            continue
        # The observed Flixcloud fetch*.flixcloud.cc HLS endpoint returns an
        # encrypted payload (not an #EXTM3U manifest). The generic HLS proxy
        # cannot decode it, so skip this known-incompatible source and let
        # race_watch continue to another provider.
        if kind in ("hls", "m3u8") and host.startswith("fetch") and host.endswith(".flixcloud.cc"):
            print(f"[RACE] skipping encrypted Flixcloud manifest source: {host}")
            continue
        if kind not in ("hls", "m3u8", "embed", "mp4", "dash"):
            continue
        usable.append(dict(stream))
    # Prefer an extracted media URL over an embed page. Some provider embed
    # pages return a branded "file not found" screen even though another
    # server in the same response has a usable HLS/MP4 source.
    usable.sort(key=lambda item: (
        1 if str(item.get("type") or "").lower() == "embed" else 0,
        -(int(item.get("priority") or 0))
    ))
    for index, item in enumerate(usable):
        item["isActive"] = index == 0
    return usable


async def _watch_one(mod, name, anilist_id, ep, audio, ctx, timeout: float = WATCH_TIMEOUT):
    key = (name, anilist_id, ep, audio)
    hit = _watch_cache.get(key)
    if hit and hit[0] > time.time():
        cached = _usable_streams(hit[1])
        if cached:
            return name, cached, 0.0, True
    t0 = time.time()
    try:
        streams = await asyncio.wait_for(mod.watch(anilist_id, audio, ep, ctx), timeout)
        streams = _usable_streams(streams)
        dt = round(time.time() - t0, 3)
        if streams:
            _watch_cache[key] = (time.time() + WATCH_CACHE_TTL, streams)
            return name, streams, dt, True
        print(f"[RACE] {name} returned no playable sources for AniList {anilist_id} ep {ep} ({audio})")
        return name, None, dt, False
    except Exception as e:
        dt = round(time.time() - t0, 3)
        print(f"[RACE] {name} watch failed for AniList {anilist_id} ep {ep} ({audio}) after {dt}s: {type(e).__name__}: {str(e)[:180]}")
        return name, None, dt, False


async def race_watch(anilist_id: int, ep: int, audio: str = "sub",
                     preferred: str | None = None,
                     excluded: set[str] | None = None,
                     fallback_mode: bool = False) -> dict | None:
    mods = providers()
    if not mods:
        return None
    ctx = await build_ctx(anilist_id)

    by_name = {name: mod for name, mod in mods}
    excluded = {str(name).lower() for name in (excluded or set())}
    candidates = []
    if preferred and preferred in by_name and preferred not in excluded:
        candidates.append(preferred)
    elif not preferred:
        current_default = default_provider()
        if current_default in by_name and current_default not in excluded:
            candidates.append(current_default)

    for name in RANKING:
        if name in by_name and name not in candidates and name not in excluded:
            candidates.append(name)
    # Sequential fallback avoids concurrent request fanout. Two attempts were
    # too restrictive: a single provider outage or stale catalogue match made
    # otherwise-available episodes fail. Keep the fanout bounded, but allow
    # several independent providers to be tried.
    candidates = candidates[:2] if fallback_mode else candidates[:4]

    provider_timeout = 12.0 if fallback_mode else WATCH_TIMEOUT
    timings = {}
    tasks = {
        asyncio.create_task(_watch_one(by_name[name], name, anilist_id, ep, audio, ctx, provider_timeout)): name
        for name in candidates
    }
    try:
        for task in asyncio.as_completed(tasks):
            result_name, streams, dt, ok = await task
            timings[result_name] = {"seconds": dt, "ok": ok}
            record_latency(result_name, dt, ok)
            if ok and streams:
                for pending_task in tasks:
                    if not pending_task.done():
                        pending_task.cancel()
                result = {"provider": result_name, "streams": streams,
                          "timings": timings, "defaultProvider": default_provider()}
                if preferred:
                    result["requestedProvider"] = preferred
                return result
    finally:
        pending_tasks = [task for task in tasks if not task.done()]
        for pending_task in pending_tasks:
            pending_task.cancel()
        if pending_tasks:
            await asyncio.gather(*pending_tasks, return_exceptions=True)
    return None


async def _episodes_one(mod, name, anilist_id, ctx):
    t0 = time.time()
    try:
        data = await asyncio.wait_for(mod.get_episodes(anilist_id, ctx), EPISODES_TIMEOUT)
        eps = (data.get("episodes") or {})
        count = sum(len(v) for v in eps.values() if isinstance(v, list))
        record_latency(name, time.time() - t0, count > 0, kind="episodes")
        return name, data if count > 0 else None
    except Exception as e:
        print(f"[RACE] {name} episodes failed: {str(e)[:120]}")
        record_latency(name, time.time() - t0, False, kind="episodes")
        return name, None


async def merged_episodes(anilist_id: int) -> dict | None:
    mods = providers()
    if not mods:
        return None
    ctx = await build_ctx(anilist_id)
    # Include more than the first three providers. Provider catalogues have
    # different coverage, so early providers returning empty episode lists
    # must not hide episodes available from later providers.
    # Query every registered provider, with a bounded concurrency limit so
    # later catalogues are not silently hidden by the first four providers.
    semaphore = asyncio.Semaphore(4)

    async def bounded(mod, name):
        async with semaphore:
            return await _episodes_one(mod, name, anilist_id, ctx)

    results = await asyncio.gather(
        *[bounded(mod, name) for name, mod in mods])
    merged = {name: data for name, data in results if data}
    if not merged:
        return None
    return {"anilistId": anilist_id, "source": "native", "providers": merged}


def merge_subtitles(streams: list) -> list:
    seen, out = set(), []
    for s in streams or []:
        for sub in s.get("subtitles") or []:
            url = sub.get("url")
            if url and url not in seen:
                seen.add(url)
                out.append(sub)
    return out


def providers_status() -> dict:
    return {
        "defaultProvider": default_provider(),
        "ranking": RANKING,
        "available": [name for name, _ in providers()],
        "latency": latency_table(),
    }
