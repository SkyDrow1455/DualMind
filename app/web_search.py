"""Free, zero-API-key live web search for backup AI providers (OpenRouter, Groq, GitHub, Mistral)."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx


def _search_ddgs_sync(query: str, max_results: int = 5) -> list[dict[str, str]]:
    from ddgs import DDGS

    results: list[dict[str, str]] = []
    seen: set[str] = set()

    def _add(title: str, uri: str, snippet: str) -> None:
        u = (uri or "").strip()
        if not u or u in seen:
            return
        seen.add(u)
        results.append(
            {
                "title": (title or u).strip()[:160],
                "uri": u,
                "snippet": (snippet or "").strip()[:360],
            }
        )

    try:
        with DDGS(timeout=10) as ddgs:
            for item in ddgs.text(query, region="wt-wt", max_results=max_results) or []:
                _add(
                    str(item.get("title") or ""),
                    str(item.get("href") or item.get("url") or ""),
                    str(item.get("body") or item.get("snippet") or ""),
                )
    except Exception:
        pass

    # Supplement with recent news if text search returned fewer than 3 hits
    if len(results) < 3:
        try:
            with DDGS(timeout=10) as ddgs:
                for item in ddgs.news(query, region="wt-wt", max_results=3) or []:
                    _add(
                        str(item.get("title") or ""),
                        str(item.get("url") or item.get("href") or ""),
                        str(item.get("body") or item.get("excerpt") or ""),
                    )
        except Exception:
            pass

    return results[:max_results]


async def _search_wikipedia_fallback(
    query: str, max_results: int = 3
) -> list[dict[str, str]]:
    """Lightweight Wikipedia API fallback if DuckDuckGo/DDGS is temporarily unavailable."""
    url = "https://es.wikipedia.org/w/api.php"
    params = {
        "action": "query",
        "list": "search",
        "srsearch": query,
        "srlimit": str(max_results),
        "format": "json",
        "utf8": "1",
    }
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(
                url,
                params=params,
                headers={"User-Agent": "DualMind/1.2 (https://github.com/SkyDrow1455/DualMind)"},
            )
            if resp.status_code != 200:
                return []
            data = resp.json()
        out: list[dict[str, str]] = []
        for item in (data.get("query") or {}).get("search") or []:
            title = str(item.get("title") or "").strip()
            snippet = str(item.get("snippet") or "")
            # Strip simple HTML highlight spans returned by Wikipedia API
            import re

            snippet = re.sub(r"<[^>]+>", "", snippet).strip()
            if title:
                page_url = f"https://es.wikipedia.org/wiki/{title.replace(' ', '_')}"
                out.append({"title": f"{title} — Wikipedia", "uri": page_url, "snippet": snippet[:320]})
        return out
    except Exception:
        return []


async def search_web_free(query: str, max_results: int = 5) -> list[dict[str, str]]:
    """Run live web search without requiring any search API key."""
    cleaned = query.strip()
    if not cleaned:
        return []
    results = await asyncio.to_thread(_search_ddgs_sync, cleaned, max_results)
    if not results:
        results = await _search_wikipedia_fallback(cleaned, max_results=min(3, max_results))
    return results[:max_results]


def format_search_results_for_prompt(
    query: str, results: list[dict[str, str]]
) -> str:
    if not results:
        return (
            f"Se buscó en internet «{query}», pero no se obtuvieron resultados recientes. "
            "Responde con la mejor información que tengas aclarando si no hay datos confirmados."
        )
    lines = [f"### Resultados de búsqueda web en tiempo real para «{query}»:"]
    for idx, r in enumerate(results, start=1):
        lines.append(f"{idx}. **{r['title']}** ({r['uri']})\n   {r['snippet']}")
    lines.append(
        "\nUsa estos resultados actualizados para dar la respuesta definitiva al usuario. "
        "NO vuelvas a emitir `[[BUSCAR: ...]]`."
    )
    return "\n".join(lines)
