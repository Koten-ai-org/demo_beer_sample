"""Payloads the stubbed browser suite returns for /api/*."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

POUR_REASON = (
    "Pour is off until LLM_API_KEY, XAI_API_KEY, or OPENAI_API_KEY is set in .env."
)
TRACE_JS = (Path(__file__).resolve().parent / "trace_stub.js").read_text(encoding="utf-8")


def config_payload(*, pour: bool) -> dict[str, Any]:
    return {
        "zeus_url": "http://localhost:8080",
        "zeus_version": "test",
        "bucket": "beer-sample",
        "scope": "_default",
        "collection": "_default",
        "mode": "analytics",
        "llm_required": True,
        "pour_enabled": pour,
        "pour_reason": "" if pour else POUR_REASON,
        "page_cap": 50,
    }


def beer_items() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for index in range(24):
        item: dict[str, Any] = {
            "name": "Duvel" if index == 0 else f"Sample Beer {index + 1}",
            "style": "Belgian Strong Ale" if index == 0 else "IPA",
            "brewery": "Moortgat" if index == 0 else "Sample Brewery",
            "city": "Breendonk",
            "country": "Belgium",
        }
        if index == 0:
            item["abv"] = 8.5
        elif index == 1:
            item["abv"] = 0
        items.append(item)
    return items


def brewery_items() -> list[dict[str, Any]]:
    return [
        {
            "name": "Moortgat",
            "city": "Breendonk",
            "state": "Antwerp",
            "country": "Belgium",
        }
    ]


def list_payload(
    items: list[dict[str, Any]],
    *,
    paging: bool = True,
    truncated: bool = True,
    offset: int = 0,
    total: int = 48,
) -> dict[str, Any]:
    return {
        "ok": True,
        "paged": True,
        "items": items,
        "cards": items,
        "paging": paging,
        "truncated": truncated,
        "offset": offset,
        "limit": 24,
        "total": total,
        "pages": 2 if paging else 1,
        "range_label": "1–24 of 48" if items else "0 shown",
        "path": ["find", "get"],
    }


def beer_detail_payload() -> dict[str, Any]:
    return {
        "ok": True,
        "path": ["get", "project"],
        "beer": {
            "id": "n_duvel",
            "name": "Duvel",
            "style": "Belgian Strong Ale",
            "abv": 8.5,
            "ibu": 0,
            "srm": 0,
            "description": "A golden Belgian ale.",
            "brewery": "Duvel Moortgat",
            "city": "Breendonk",
            "state": "Antwerp",
            "country": "Belgium",
        },
        "brewery": {
            "id": "duvel_moortgat",
            "name": "Duvel Moortgat",
            "city": "Breendonk",
            "state": "Antwerp",
            "country": "Belgium",
        },
    }


def search_payload() -> dict[str, Any]:
    item = {
        "name": "Duvel",
        "style": "Belgian Strong Ale",
        "brewery": "Moortgat",
        "city": "Breendonk",
        "country": "Belgium",
        "abv": 8.5,
    }
    return {
        "ok": True,
        "items": [item],
        "cards": [item],
        "lede": "Duvel",
        "path": ["find", "get"],
        "trace": {"notes": ["stubbed pour"]},
    }


class Stub:
    """Records /api calls and answers them from the attributes below."""

    def __init__(self) -> None:
        self.urls: list[str] = []
        self.config: dict[str, Any] = config_payload(pour=False)
        self.beers: Any = list_payload(beer_items())
        self.breweries: Any = list_payload(brewery_items(), total=1)
        self.search: Any = search_payload()
        self.beer: Any = beer_detail_payload()

    def install(self, page) -> None:
        page.route(
            "**/zeus_client_chat_trace.js",
            lambda route: route.fulfill(
                status=200,
                content_type="text/javascript",
                body=TRACE_JS,
            ),
        )
        page.route("**/api/**", self._answer)

    def _body(self, value: Any, url: str) -> dict[str, Any]:
        if callable(value):
            return value(url)
        return value

    def _answer(self, route) -> None:
        url = route.request.url
        self.urls.append(url)
        path = urlparse(url).path
        if path == "/api/config":
            payload = self.config
        elif path == "/api/beers":
            payload = self._body(self.beers, url)
        elif path == "/api/breweries":
            payload = self._body(self.breweries, url)
        elif path == "/api/search":
            payload = self._body(self.search, url)
        elif path.startswith("/api/beer/"):
            payload = self._body(self.beer, url)
        else:
            raise AssertionError("unexpected API call " + url)
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(payload),
        )
