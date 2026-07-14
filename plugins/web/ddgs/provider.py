"""Free Bing search exposed through the existing ``ddgs`` provider slot.

Subclasses the plugin-facing :class:`agent.web_search_provider.WebSearchProvider`.
The legacy in-tree module ``tools.web_providers.ddgs`` was removed in the
same commit that moved this code under ``plugins/``; this file is now the
canonical implementation.

Production cannot reliably reach the engines selected by ``ddgs auto``, and
the package's disabled Bing engine uses a TLS client that is unstable on this
host. Search therefore uses the project's existing ``httpx`` and ``lxml``
dependencies to query and parse Bing directly.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict

from agent.web_search_provider import WebSearchProvider

logger = logging.getLogger(__name__)

_BING_SEARCH_URL = "https://www.bing.com/search"
_BING_FAILURE_COOLDOWN_SECONDS = 60.0
_BING_SEARCH_LOCK = threading.Lock()
_bing_last_failure_at = 0.0


class DDGSWebSearchProvider(WebSearchProvider):
    """Free Bing HTML search provider.

    No API key is needed. Network and parsing errors are returned as typed
    tool failures rather than raised into the agent loop.
    """

    @property
    def name(self) -> str:
        return "ddgs"

    @property
    def display_name(self) -> str:
        return "Bing (free search)"

    def is_available(self) -> bool:
        """Return True when the direct Bing client dependencies are importable.

        Probes the import once; cheap because Python caches the import. Must
        NOT perform network I/O — runs at tool-registration time and on every
        ``hermes tools`` paint.
        """
        try:
            import httpx  # noqa: F401
            from lxml import html  # noqa: F401

            return True
        except ImportError:
            return False

    def supports_search(self) -> bool:
        return True

    def supports_extract(self) -> bool:
        return False

    def search(self, query: str, limit: int = 5) -> Dict[str, Any]:
        """Execute a direct Bing search and return normalized results."""
        global _bing_last_failure_at

        try:
            import httpx
            from lxml import html
        except ImportError:
            return {
                "success": False,
                "error": "Bing search requires the installed httpx and lxml packages.",
            }

        safe_limit = min(max(1, int(limit)), 10)
        is_chinese = any("\u4e00" <= char <= "\u9fff" for char in query)

        with _BING_SEARCH_LOCK:
            retry_after = _BING_FAILURE_COOLDOWN_SECONDS - (
                time.monotonic() - _bing_last_failure_at
            )
            if _bing_last_failure_at and retry_after > 0:
                return {
                    "success": False,
                    "error": (
                        "Bing search is temporarily cooling down after a network "
                        f"failure; retry after {max(1, int(retry_after))} seconds."
                    ),
                }

            try:
                web_results = []
                headers = {
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 Chrome/126.0 Safari/537.36"
                    ),
                    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7" if is_chinese else "en-US,en;q=0.9",
                }
                params = {
                    "q": query,
                    "count": str(safe_limit),
                    "setlang": "zh-hans" if is_chinese else "en",
                    "cc": "cn" if is_chinese else "us",
                }
                with httpx.Client(headers=headers, follow_redirects=True, timeout=8.0) as client:
                    response = client.get(_BING_SEARCH_URL, params=params)
                    response.raise_for_status()
                root = html.fromstring(response.text)
                for node in root.xpath("//li[contains(@class, 'b_algo')]"):
                    title = " ".join(
                        text.strip() for text in node.xpath(".//h2/a//text()") if text.strip()
                    )
                    url = str(node.xpath("string(.//h2/a/@href)")).strip()
                    description = " ".join(
                        text.strip() for text in node.xpath(".//p//text()") if text.strip()
                    )
                    if not url:
                        continue
                    web_results.append(
                        {
                            "title": title,
                            "url": url,
                            "description": description,
                            "position": len(web_results) + 1,
                        }
                    )
                    if len(web_results) >= safe_limit:
                        break
                _bing_last_failure_at = 0.0
            except (httpx.HTTPError, ValueError) as exc:
                _bing_last_failure_at = time.monotonic()
                logger.warning("Bing search error: %s", exc)
                return {"success": False, "error": f"Bing search failed: {exc}"}

        if not web_results:
            return {"success": False, "error": "Bing search returned no usable results."}

        logger.info("Bing search '%s': %d results (limit %d)", query, len(web_results), limit)
        return {"success": True, "data": {"web": web_results}}

    def get_setup_schema(self) -> Dict[str, Any]:
        return {
            "name": "Bing (free search)",
            "badge": "free · no key · search only",
            "tag": "Direct Bing HTML search — no API key (pair with any extract provider)",
            "env_vars": [],
            # Trigger `_run_post_setup("ddgs")` after the user picks this row
            # so the ddgs Python package gets pip-installed on first selection.
            "post_setup": "ddgs",
        }
