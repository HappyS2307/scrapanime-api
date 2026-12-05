import asyncio
import re


from src.providers import _cache
from src.providers._http import UA, fetch_json, fetch_response
from src.providers._match import (\n    build_titles, dice_coeff, episode_meta, expected_count, get_prequel_offset,\n)
from src.providers._media import build_ctx

NAME = "kaa"
BASE = "https://kaa.lt"
HLS_BASE = "https://hls.krussdomi.com/manifest"

_JSON_HEADERS = {"User-Agent": UA, "Accept": "application/json"}


async def kaa_search(query: str) -> list:

    res = await fetch_response(f"{BASE}/api/fsearch", method="POST",
                               headers={**_JSON_HEADERS, "Content-Type": "application/json"},
                               json_body={"page": 1, "query": query}, timeout=20.0)
    if res.status_code != 200:
        raise RuntimeError(f"kaa fsearch HTTP {res.status_code}")
    data = res.json()
    result = data.get("result") if isinstance(data, dict) else None
    return result if isinstance(result, list) else []


async def kaa_show_info(show_slug: str):
    return await fetch_json(f"{BASE}/api/show/{show_slug}")


async def kaa_episode_page(show_slug: str, ep: int):
    return await fetch_json(f"{BASE}/api/show/{show_slug}/episodes?ep={ep}&lang=ja-JP")


async def kaa_all_episodes(show_slug: str) -> list:
    first = await kaa_episode_page(show_slug, 1)
    first = first if isinstance(first, dict) else {}
    pages = first.get("pages") if isinstance(first.get("pages"), list) else []
    all_eps = list(first.get("result")) if isinstance(first.get("result"), list) else []

    if len(pages) > 1:
        async def _one(pg):
            eps = pg.get("eps") if isinstance(pg, dict) else None
            start_ep = (eps or [None])[0]
            if not start_ep:
                return []
            d = await kaa_episode_page(show_slug, start_ep)
            d = d if isinstance(d, dict) else {}
            return d.get("result") if isinstance(d.get("result"), list) else []

        rest = await asyncio.gather(*[_one(pg) for pg in pages[1:]])
        for batch in rest:
            all_eps.extend(batch)

    return all_eps


async def kaa_episode_servers(show_slug: str, full_ep_slug: str):
    return await fetch_json(f"{BASE}/api/show/{show_slug}/episode/{full_ep_slug}")


def build_kaa_queries(titles: list) -> list:
    queries, seen = [], set()

    def _add(q):
        if q and q not in seen:
            seen.add(q)
            queries.append(q)

    for title in (titles or [])[:4]:
        if re.search(r"[\u3000-\u9fff\u4e00-\u9faf]", title):
            continue
        clean = re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", title, flags=re.ASCII)).strip()
        if not clean or len(clean) < 3:
            continue
        words = [w for w in clean.split(" ") if w]
        if len(words) <= 3:
            _add(clean)
        else:
            _add(" ".join(words[:2]))
            _add(" ".join(words[:3]))
    return queries


def score_candidate(candidate: dict, titles: list, season_year, anilist_format) -> float:
    title_en = candidate.get("title_en") or ""
    title_jp = candidate.get("title") or ""
    try:
        kaa_year = int(candidate.get("year"))
    except (TypeError, ValueError):
        kaa_year = 0
    kaa_type = str(candidate.get("type") or "").lower()

    base = 0.0
    for t in (titles or [])[:3]:
        if re.search(r"[\u3000-\u9fff\u4e00-\u9faf]", t):
            continue
        base = max(base, dice_coeff(t, title_en), dice_coeff(t, title_jp))

    year_mult = 1.0
    if season_year and kaa_year:
        diff = abs(int(season_year) - kaa_year)
        if diff == 0:
            year_mult = 1.2
        elif diff == 1:
            year_mult = 0.8
        else:
            year_mult = 0.5

    type_mult = 1.0
    af = str(anilist_format or "").upper()
    if af == "MOVIE" and kaa_type != "movie":
        type_mult = 0.25
    elif af != "MOVIE" and kaa_type == "movie":
        type_mult = 0.25
    elif af in ("OVA", "ONA", "SPECIAL") and kaa_type == "tv":
        type_mult = 0.5
    elif af == "TV" and kaa_type in ("ova", "special"):
        type_mult = 0.5

    return min(1, base * year_mult) * type_mult


async def resolve_series(anilist_id: int, ctx: dict | None = None) -> dict:
    ctx = ctx or await build_ctx(anilist_id)
    key = f"np:{NAME}:{anilist_id}"
    hit = _cache.cached(key, _cache.SHOW_IDENTITY_TTL)
    if hit is not None:
        return hit
    media = ctx["media"]
    titles = build_titles(media, ctx.get("anizip"))
    queries = build_kaa_queries(titles)
    season_year = (media or {}).get("seasonYear")
    fmt = (media or {}).get("format")

    if not queries:
        raise RuntimeError(f"KAA: no usable search queries for AniList {anilist_id}")

    async def _one(q):
        try:
            return await kaa_search(q)
        except Exception:
            return []

    all_candidates: dict = {}
    for results in await asyncio.gather(*[_one(q) for q in queries]):
        for r in results or []:
            if isinstance(r, dict) and r.get("slug") not in all_candidates:
                all_candidates[r["slug"]] = r

    if not all_candidates:
        raise RuntimeError(f"KAA: no search results for AniList {anilist_id}")

    scored = []
    for _slug, candidate in all_candidates.items():
        score = score_candidate(candidate, titles, season_year, fmt)
        if score >= 0.5:
            scored.append({
                "slug": candidate.get("slug"),
                "title": candidate.get("title_en") or candidate.get("title"),
                "locales": candidate.get("locales") if isinstance(candidate.get("locales"), list) else [],
                "score": score,
            })
    scored.sort(key=lambda x: x["score"], reverse=True)

    if not scored:
        raise RuntimeError(f"KAA: no confident match for AniList {anilist_id}")
    best = scored[0]
    if best["score"] < 0.6:
        raise RuntimeError(
            f"KAA: low confidence match for AniList {anilist_id} "
            f'\u2014 best "{best["slug"]}" score {best["score"]:.3f}'
        )
    data = {"slug": best["slug"], "title": best["title"],
            "locales": best["locales"], "score": best["score"]}
    _cache.set(key, data, _cache.SHOW_IDENTITY_TTL)
    return data


async def build_ep_map(show_slug: str, show_info: dict) -> list:
    show_info = show_info if isinstance(show_info, dict) else {}
    if show_info.get("type") == "movie":
        m = re.search(r"/(ep-(\d+)-([a-f0-9]+))$", show_info.get("watch_uri") or "", re.IGNORECASE)
        if m:
            return [{"number": 1, "fullSlug": m.group(1)}]
        return []
    episodes = await kaa_all_episodes(show_slug)
    out = []
    for e in episodes:
        if not isinstance(e, dict):
            continue
        out.append({
            "number": e.get("episode_number"),
            "fullSlug": f"ep-{e.get('episode_number')}-{e.get('slug')}",
            "title": e.get("title"),
            "duration": round(e.get("duration_ms") / 1000) if e.get("duration_ms") else None,
        })
    return out


def _norm_num(num):
    if isinstance(num, float) and num.is_integer():
        return int(num)
    return num


def _map_source_episodes(ep_map: list, expected: int | None, offset: int) -> list:
    """Return (local episode, provider episode) pairs without guessing.

    Some catalogues expose a sequel as a franchise-wide episode range while
    others expose each season starting at episode 1. Use the AniList prequel
    offset only when the provider actually has coverage in that offset range.
    """
    valid = []
    for item in ep_map or []:
        number = _norm_num((item or {}).get("number"))
        if isinstance(number, (int, float)) and not isinstance(number, bool) and number >= 1:
            valid.append((int(number), item))

    use_offset = False
    if expected and offset > 0:
        local_hits = sum(1 for number, _ in valid if 1 <= number <= expected)
        offset_hits = sum(1 for number, _ in valid if offset < number <= offset + expected)
        has_later_numbers = any(number > expected for number, _ in valid)
        use_offset = offset_hits > 0 and (
            offset_hits > local_hits
            or (offset_hits == local_hits and has_later_numbers)
        )

    mapped = []
    for source_number, item in valid:
        local_number = source_number - offset if use_offset else source_number
        if local_number >= 1 and (not expected or local_number <= expected):
            mapped.append((local_number, source_number, item))
    mapped.sort(key=lambda row: row[0])
    return mapped


async def get_episodes(anilist_id: int, ctx: dict | None = None) -> dict:
    ctx = ctx or await build_ctx(anilist_id)
    media = ctx["media"]
    series = await resolve_series(anilist_id, ctx)
    show_info = await kaa_show_info(series["slug"])
    show_info = show_info if isinstance(show_info, dict) else {}

    locales = show_info.get("locales") if isinstance(show_info.get("locales"), list) else series.get("locales")
    has_dub = "en-US" in (locales or [])

    ep_map = await build_ep_map(series["slug"], show_info)
    if not ep_map:
        raise RuntimeError(f"KAA: no episodes found for AniList {anilist_id} (slug: {series['slug']})")

    expected = expected_count(media, ctx.get("anizip"))
    offset = await get_prequel_offset(anilist_id)
    mapped_episodes = _map_source_episodes(ep_map, expected, offset)
    if not mapped_episodes:
        raise RuntimeError(f"KAA: no safely mapped episodes for AniList {anilist_id}")
    episode_offset = offset if any(source_num != local_num for local_num, source_num, _ in mapped_episodes) else 0
    sub, dub = [], []

    for num, source_num, ep in mapped_episodes:
        meta = episode_meta(num, ctx)
        base = {
            "number": num,
            "title": meta["title"] or ep.get("title") or f"Episode {num}",
            "duration": meta["duration"] if meta["duration"] is not None else ep.get("duration"),
            "filler": meta["filler"],
            "uncensored": False,
            "description": meta["description"],
            "image": meta["image"],
            "airDate": meta["airDate"],
            "sourceNumber": source_num,
        }
        sub.append({"id": f"watch/{NAME}/{anilist_id}/sub/{NAME}-{num}", **base, "audio": "sub"})
        if has_dub:
            dub.append({"id": f"watch/{NAME}/{anilist_id}/dub/{NAME}-{num}", **base, "audio": "dub"})

    return {
        "meta": {
            "id": series["slug"],
            "title": series["title"],
            "source": NAME,
            "matchScore": round(series["score"], 3),
            "numbering": "standard",
            "episodeOffset": episode_offset,
        },
        "episodes": {"sub": sub, "dub": dub},
    }


async def watch(anilist_id: int, audio: str, ep: int, ctx: dict | None = None) -> list:
    ctx = ctx or await build_ctx(anilist_id)
    series = await resolve_series(anilist_id, ctx)
    show_info = await kaa_show_info(series["slug"])
    show_info = show_info if isinstance(show_info, dict) else {}

    locales = show_info.get("locales") if isinstance(show_info.get("locales"), list) else series.get("locales")
    if audio == "dub" and "en-US" not in (locales or []):
        raise RuntimeError(f"KAA: no English dub for AniList {anilist_id}")

    ep_map = await build_ep_map(series["slug"], show_info)
    media = ctx["media"]
    expected = expected_count(media, ctx.get("anizip"))
    offset = await get_prequel_offset(anilist_id)
    mapped_episodes = _map_source_episodes(ep_map, expected, offset)
    try:
        target = int(ep)
    except (TypeError, ValueError):
        target = None
    found_row = next((row for row in mapped_episodes if row[0] == target), None)
    found = found_row[2] if found_row else None
    if not found:
        raise RuntimeError(f"KAA: episode {ep} not found for AniList {anilist_id}")

    episode_data = await kaa_episode_servers(series["slug"], found["fullSlug"])
    episode_data = episode_data if isinstance(episode_data, dict) else {}
    servers = episode_data.get("servers") if isinstance(episode_data.get("servers"), list) else []
    if not servers:
        raise RuntimeError(f"KAA: no streams for episode {ep} (AniList {anilist_id})")

    streams = []
    for s in servers:
        s = s if isinstance(s, dict) else {}
        src = s.get("src")
        if not src:
            continue
        m = re.search(r"[?&]id=([^&]+)", src)
        if not m:
            continue
        streams.append({
            "url": f"{HLS_BASE}/{m.group(1)}/master.m3u8",
            "type": "hls",
            "server": s.get("name") or "KAA",
            "audio": audio,
            "referer": "https://krussdomi.com/",
            "priority": 1,
            "isActive": True,
        })

    if not streams:
        raise RuntimeError(f"KAA: could not resolve stream for episode {ep}")
    return streams
