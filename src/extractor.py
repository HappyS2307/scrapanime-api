import json
import httpx
from fastapi import HTTPException
from src.config import ANILIST_URL, iter_miruro_pipe_targets
from src.parser import encode_pipe_request, decode_pipe_response, deep_translate

try:
    # Use Cloudflare Workers' native Fetch API for outbound HTTP requests.
    # This avoids depending on Python socket-based transport behavior in Pyodide.
    from workers import fetch as workers_fetch
except Exception:
    workers_fetch = None


ANIMAP_BASE = "https://animap.id"
# AniList explicitly returned a manual 403 block for this Worker. Do not retry it.
ANILIST_BLOCKED = True


def _animap_to_media(item: dict) -> dict:
    """Convert AniMap's AniList-keyed record into the subset of AniList Media fields used here."""
    def date_part(key):
        value = item.get(key)
        return int(value) if value not in (None, "", 0, "0") else None

    cover = item.get("cover_image") or item.get("picture") or item.get("thumbnail")
    banner = item.get("banner_image")
    romaji = item.get("title_romaji") or item.get("title") or item.get("title_english")
    english = item.get("title_english") or item.get("title")
    native = item.get("title_native")
    studios = item.get("studios") or []
    if isinstance(studios, dict):
        studios = studios.get("nodes") or []
    studio_nodes = [
        {"name": s if isinstance(s, str) else s.get("name"), "isAnimationStudio": True}
        for s in studios if (isinstance(s, str) or isinstance(s, dict))
    ]
    tags = item.get("tags") or []
    tag_nodes = [
        {"name": t if isinstance(t, str) else t.get("name"),
         "rank": (t.get("rank") if isinstance(t, dict) else None),
         "isMediaSpoiler": False}
        for t in tags if (isinstance(t, str) or isinstance(t, dict))
    ]
    return {
        "id": int(item.get("anilist_id") or item.get("id") or 0),
        "idMal": item.get("id_mal") or item.get("mal_id"),
        "title": {"romaji": romaji, "english": english, "native": native},
        "description": item.get("description"),
        "coverImage": {"large": cover, "extraLarge": cover, "color": None},
        "bannerImage": banner,
        "format": item.get("format"),
        "season": item.get("season"),
        "seasonYear": date_part("season_year"),
        "episodes": item.get("episodes"),
        "duration": item.get("duration"),
        "status": item.get("status"),
        "averageScore": item.get("average_score") or item.get("averageScore"),
        "meanScore": item.get("mean_score") or item.get("meanScore"),
        "popularity": item.get("popularity"),
        "favourites": item.get("favourites") or item.get("favorites"),
        "genres": item.get("genres") or [],
        "tags": tag_nodes,
        "source": item.get("source"),
        "countryOfOrigin": item.get("country_of_origin"),
        "isAdult": bool(item.get("is_adult", item.get("isAdult", False))),
        "studios": {"nodes": studio_nodes},
        "nextAiringEpisode": None,
        "startDate": {"year": date_part("start_year"), "month": date_part("start_month"), "day": date_part("start_day")},
        "endDate": {"year": date_part("end_year"), "month": date_part("end_month"), "day": date_part("end_day")},
        "synonyms": item.get("synonyms") or [],
        "siteUrl": f"https://anilist.co/anime/{item.get('anilist_id')}",
        "externalLinks": [],
        "characters": {"edges": []},
        "staff": {"edges": []},
        "relations": {"edges": []},
        "recommendations": {"nodes": []},
        "streamingEpisodes": [],
        "stats": {"scoreDistribution": [], "statusDistribution": []},
    }


async def _animap_json(url: str) -> dict | list:
    headers = {"Accept": "application/json", "User-Agent": "KuhiAPI/2.0 (AniMap metadata fallback)"}
    if workers_fetch is not None:
        response = await workers_fetch(url, method="GET", headers=headers)
        status = int(response.status)
        text = await response.text()
        if status != 200:
            raise RuntimeError(f"AniMap returned HTTP {status}: {' '.join(text.split())[:160]}")
        return json.loads(text)
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
        response = await client.get(url, headers=headers)
    if response.status_code != 200:
        raise RuntimeError(f"AniMap returned HTTP {response.status_code}: {' '.join(response.text.split())[:160]}")
    return response.json()


async def _animap_fallback(query: str, variables: dict | None) -> dict:
    """Use AniMap's open mapping/search API when AniList blocks this Worker egress."""
    variables = variables or {}
    q = query.lower()
    if "media(id:" in q and variables.get("id"):
        anime_id = int(variables["id"])
        record = await _animap_json(f"{ANIMAP_BASE}/api/anilist/{anime_id}")
        return {"Media": _animap_to_media(record)}

    if "page" in q and "media(search:" in q and variables.get("search"):
        from urllib.parse import quote
        search_term = str(variables["search"]).strip()
        page = max(1, int(variables.get("page", 1) or 1))
        per_page = max(1, min(50, int(variables.get("perPage", 20) or 20)))
        limit = min(100, page * per_page)
        records = await _animap_json(
            f"{ANIMAP_BASE}/api/search?q={quote(search_term, safe='')}&limit={limit}"
        )
        ids = []
        seen = set()
        for row in records if isinstance(records, list) else []:
            values = row.get("anilist_id") or []
            if isinstance(values, int):
                values = [values]
            for value in values:
                try:
                    value = int(value)
                except (TypeError, ValueError):
                    continue
                if value > 0 and value not in seen:
                    seen.add(value)
                    ids.append(value)
        from asyncio import gather
        mapped = await gather(*[
            _animap_json(f"{ANIMAP_BASE}/api/anilist/{anime_id}")
            for anime_id in ids[(page - 1) * per_page:page * per_page]
        ], return_exceptions=True)
        media = [_animap_to_media(row) for row in mapped if isinstance(row, dict)]
        return {"Page": {
            "pageInfo": {
                "total": len(ids), "currentPage": page,
                "lastPage": page + 1 if len(ids) >= limit else page,
                "hasNextPage": len(ids) >= limit, "perPage": per_page,
            },
            "media": media,
        }}

    raise HTTPException(
        status_code=503,
        detail="AniList is blocking this Worker. AniMap fallback currently supports anime search and lookup by AniList ID; this endpoint needs a separate fallback.",
    )


async def anilist_query(query: str, variables: dict = None):
    if ANILIST_BLOCKED:
        return await _animap_fallback(query, variables)

    body = {"query": query}
    if variables:
        body["variables"] = variables

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36",
        # Do not impersonate the Miruro website when calling AniList directly.
    }

    try:
        if workers_fetch is not None:
            response = await workers_fetch(
                ANILIST_URL,
                method="POST",
                headers=headers,
                body=json.dumps(body),
            )
            status = int(response.status)
            response_text = await response.text()
            if status == 403:
                print("[KUHI API] AniList returned 403; using AniMap fallback")
                return await _animap_fallback(query, variables)
            if status != 200:
                excerpt = " ".join(response_text.split())[:300]
                raise HTTPException(
                    status_code=502,
                    detail=f"AniList upstream returned HTTP {status}: {excerpt or 'no response body'}",
                )
            try:
                payload = json.loads(response_text)
            except Exception:
                raise HTTPException(status_code=502, detail="AniList returned invalid JSON")
        else:
            async with httpx.AsyncClient(timeout=15.0) as client:
                res = await client.post(ANILIST_URL, json=body, headers=headers)
            if res.status_code == 403:
                print("[KUHI API] AniList returned 403; using AniMap fallback")
                return await _animap_fallback(query, variables)
            if res.status_code != 200:
                excerpt = " ".join(res.text.split())[:300]
                raise HTTPException(
                    status_code=502,
                    detail=f"AniList upstream returned HTTP {res.status_code}: {excerpt or 'no response body'}",
                )
            payload = res.json()

        errors = payload.get("errors")
        if errors:
            message = str((errors[0] or {}).get("message", "GraphQL request failed"))[:180]
            raise HTTPException(status_code=502, detail=f"AniList GraphQL error: {message}")
        return payload.get("data", {})
    except HTTPException:
        raise
    except Exception as exc:
        print(f"[KUHI API] AniList request failed: {type(exc).__name__}: {str(exc)[:240]}")
        raise HTTPException(
            status_code=502,
            detail=f"AniList connection failed ({type(exc).__name__})",
        ) from exc


async def fetch_raw_episodes(anilist_id: int) -> dict:
    payload = {
        "path": "episodes",
        "method": "GET",
        "query": {"anilistId": anilist_id},
        "body": None,
        "version": "0.1.0",
    }
    encoded_req = encode_pipe_request(payload)

    async with httpx.AsyncClient(timeout=15.0) as client:
        last_status = None
        for pipe_target, headers in iter_miruro_pipe_targets(encoded_req):
            print(f"\n[KUHI API] executing pipe for raw episodes:", pipe_target)
            try:
                res = await client.get(pipe_target, headers=headers)
                last_status = res.status_code
                if res.status_code == 200:
                    data = decode_pipe_response(res.text.strip())
                    deep_translate(data)
                    return data
            except Exception as e:
                print(f"[KUHI API] Failed to connect to {pipe_target}: {e}")

        raise HTTPException(status_code=last_status or 502, detail="pipe request failed")
