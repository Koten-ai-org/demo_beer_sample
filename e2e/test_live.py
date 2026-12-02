"""Catalog lists against a reachable Zeus. Run with pytest e2e -m live."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import expect

from nav import expect_cards


@pytest.mark.live
def test_live_beers(page) -> None:
    page.goto("/")
    expect_cards(page)
    expect(page.locator("#chips")).to_be_visible()
    expect(page.locator("#mode-beers")).to_have_class(re.compile(r"\bon\b"))


@pytest.mark.live
def test_live_breweries(page) -> None:
    page.goto("/")
    page.locator("#mode-breweries").click()
    expect(page.locator("#chips")).to_be_hidden()
    expect_cards(page)
    expect(page.locator("#section-title")).to_have_text("Breweries")


@pytest.mark.live
def test_live_paging(page) -> None:
    page.goto("/")
    expect_cards(page)
    nxt = page.get_by_role("button", name="Next")
    if nxt.is_visible():
        nxt.click()
        page.wait_for_function(
            """() => {
              const meta = document.querySelector('#meta');
              return !!meta && !meta.textContent.startsWith('Pouring');
            }""",
            timeout=60_000,
        )
        if page.locator("#meta").inner_text().startswith("Error:"):
            raise AssertionError(page.locator("#meta").inner_text())
        expect(page.locator("article.card, .empty").first).to_be_visible()
    else:
        expect(page.locator("#pager")).to_be_hidden()
