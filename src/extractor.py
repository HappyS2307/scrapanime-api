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


async def anilist_query(query: str, variables: dict = None):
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
