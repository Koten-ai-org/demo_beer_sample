"""Pour checks. Run with pytest e2e -m pour. The process needs an LLM key."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import expect

from nav import expect_cards, expect_settled


@pytest.mark.pour
def test_pour_chip_and_duvel(page) -> None:
    page.set_default_timeout(180_000)
    page.goto("/")
    expect(page.locator("#go")).to_be_enabled(timeout=30_000)
    page.get_by_role("button", name="What beers are made from fruit?", exact=True).click()
    expect(page.locator("#q")).to_have_value("What beers are made from fruit?")
    expect_settled(page, timeout=180_000)
    expect(page.locator("article.card, .empty").first).to_be_visible()
    expect(page.locator("#chips")).to_be_visible()
    expect(page.locator(".you").last).to_have_text("What beers are made from fruit?")
    page.locator("#q").fill("Duvel")
    page.locator("#go").click()
    expect(page.locator("article.card").filter(has_text="Duvel").first).to_be_visible()
    expect(page.locator(".you").last).to_have_text("Duvel")
    expect(page.locator("#chips")).to_be_visible()


@pytest.mark.pour
def test_pour_fruits_question(page) -> None:
    page.set_default_timeout(180_000)
    page.goto("/")
    expect(page.locator("#go")).to_be_enabled(timeout=30_000)
    page.locator("#q").fill("What beers are made from fruits?")
    page.locator("#go").click()
    expect_settled(page, timeout=180_000)
    expect(page.locator("article.card, .empty").first).to_be_visible()
    lede = page.locator("#section-title").get_attribute("title") or ""
    assert lede.strip()
    expect(page.locator("#answer")).to_have_text(lede.strip())
    expect(page.locator("#chips")).to_be_visible()


@pytest.mark.pour
def test_pour_debug_trace(page) -> None:
    page.set_default_timeout(180_000)
    page.goto("/?debug=true")
    expect(page.locator("#go")).to_be_enabled(timeout=30_000)
    expect(page.locator("#debug-toggle")).to_be_visible(timeout=30_000)
    expect_cards(page)
    expect(page.locator("#debug-panel")).to_have_class(re.compile(r"\bis-hidden\b"))
    page.get_by_role("button", name="New chat", exact=True).click()
    expect_cards(page)
    expect(page.locator("#debug-panel")).to_have_class(re.compile(r"\bis-hidden\b"))
    assert "debug=true" in page.url
    page.locator("#q").fill("Duvel")
    page.locator("#go").click()
    expect(page.locator("#debug-panel")).not_to_have_class(
        re.compile(r"\bis-hidden\b"),
        timeout=180_000,
    )
    assert "debug=true" in page.url
