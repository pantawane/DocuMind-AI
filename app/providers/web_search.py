"""Tavily search with a cancellable deadline for the synchronous graph."""

import asyncio
from threading import BoundedSemaphore

import httpx

from app.core.config import get_settings
from app.core.exceptions import ExternalProviderError

settings = get_settings()
# Bound work per process even if many requests reach web fallback together.
_search_slots = BoundedSemaphore(4)


async def _search(query: str) -> dict:
    async with httpx.AsyncClient(timeout=settings.tavily_timeout) as client:
        response = await client.post(
            "https://api.tavily.com/search",
            headers={"Authorization": f"Bearer {settings.tavily_api_key}"},
            json={
                "query": query,
                "max_results": 5,
                "topic": "general",
                "search_depth": "basic",
                "include_answer": True,
                "include_raw_content": False,
            },
        )
        response.raise_for_status()
        result = response.json()
        if not isinstance(result, dict) or not isinstance(result.get("results"), list):
            raise ValueError("Unexpected web search response")
        return result


def run_tavily_search(query: str) -> dict:
    """Run from the synchronous LangGraph node. Cancel and close on timeout."""
    if not settings.tavily_api_key:
        raise RuntimeError("TAVILY_API_KEY is missing")
    if not _search_slots.acquire(blocking=False):
        raise ExternalProviderError("Web search busy", "external_provider.busy", status_code=503)
    try:
        # HTTPX limits individual I/O operations. wait_for also bounds slow streams.
        return asyncio.run(asyncio.wait_for(_search(query), timeout=settings.tavily_timeout))
    except (asyncio.TimeoutError, httpx.TimeoutException):
        raise ExternalProviderError(
            "Web search timed out", "external_provider.timeout", status_code=504
        ) from None
    except (httpx.HTTPError, ValueError):
        raise ExternalProviderError("Web search unavailable") from None
    finally:
        _search_slots.release()
