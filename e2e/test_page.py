"""Stubbed browser checks. These do not call Zeus."""

from __future__ import annotations

from playwright.sync_api import expect

from catalog import POUR_REASON, beer_items, config_payload, list_payload


def test_config_fills_the_header_and_keeps_pour_off(page, stub) -> None:
    page.goto("/")
    expect(page.locator("#host")).to_have_text("localhost:8080")
    expect(page.locator("#scope")).to_have_text("beer-sample/_default/_default")
    expect(page.locator("#kicker")).to_have_text(
        "COUCHBASE BEER-SAMPLE · ZEUS _DEFAULT · ANALYTICS"
    )
    expect(page.locator("#ready")).to_have_text(POUR_REASON)
    expect(page.locator("#go")).to_be_disabled()
    expect(page.locator("#q")).to_be_disabled()


def test_beers_render_cards_style_brewery_and_abv(page, stub) -> None:
    page.goto("/")
    expect(page.locator("article.card")).to_have_count(24)
    duvel = page.locator("article.card").filter(has_text="Duvel")
    expect(duvel.locator(".subline")).to_have_text("Belgian Strong Ale · Moortgat")
    expect(duvel.locator(".abv")).to_have_text("8.5% ABV")
    zero = page.locator("article.card").filter(
        has=page.get_by_role("heading", name="Sample Beer 2", exact=True)
    )
    expect(zero.locator(".abv")).to_have_count(0)
    assert any("/api/beers?limit=24" in url and "offset=" not in url for url in stub.urls)


def test_fast_searches_and_facets_stay_on_the_rail(page, stub) -> None:
    page.goto("/")
    expect(page.locator("#chips")).to_be_visible()
    expect(page.get_by_role("button", name="What beers are porters?", exact=True)).to_be_visible()
    expect(page.locator("#facets button")).to_have_count(2)
    ipa = page.locator("#facets button[aria-label='IPA, 23']")
    expect(ipa).to_be_visible()
    ipa.click()
    expect(page.locator("#q")).to_have_value("")
    expect(ipa).to_have_attribute("aria-pressed", "true")
    expect(page.locator("article.card").filter(has_text="Duvel")).to_be_hidden()
    expect(
        page.locator("article.card").filter(
            has=page.get_by_role("heading", name="Sample Beer 2", exact=True)
        )
    ).to_be_visible()
    expect(page.locator("#meta")).to_have_text("23 of 24 · IPA")
    assert not any("/api/search?" in url for url in stub.urls)
    assert not any("/api/breweries?" in url for url in stub.urls)


def test_all_clears_the_box_and_reloads_the_list(page, stub) -> None:
    page.goto("/")
    expect(page.locator("article.card").first).to_be_visible()
    page.locator("#q").evaluate("(el) => { el.value = 'IPA'; }")
    page.get_by_role("button", name="New chat", exact=True).click()
    expect(page.locator("#q")).to_have_value("")
    beers = [url for url in stub.urls if "/api/beers?" in url]
    assert len(beers) >= 2
    assert "offset=" not in beers[-1]


def test_chip_and_pour_submit_the_box(page, stub) -> None:
    stub.config = config_payload(pour=True)
    page.goto("/")
    expect(page.locator("#ready")).to_have_text("Zeus test · ready")
    expect(page.locator("#go")).to_be_enabled()
    page.get_by_role("button", name="What beers are porters?", exact=True).click()
    expect(page.locator("#q")).to_have_value("What beers are porters?")
    porter = [url for url in stub.urls if "/api/search?" in url and "porters" in url]
    assert porter
    assert "entity=" not in porter[-1]
    page.locator("#q").fill("Duvel")
    page.locator("#go").click()
    duvel = [url for url in stub.urls if "/api/search?" in url and "q=Duvel" in url]
    assert duvel
    assert "entity=" not in duvel[-1]
    expect(page.locator(".you").last).to_have_text("Duvel")
    expect(page.locator("#answer")).to_have_text("Duvel")
    expect(page.locator(".subline")).to_contain_text("Breendonk, Belgium")
    expect(page.locator("#chips")).to_be_visible()


def test_search_url_opens_duvel(page, stub) -> None:
    stub.config = config_payload(pour=True)
    page.goto("/search?q=Duvel")
    expect(page.locator("#q")).to_have_value("Duvel")
    expect(page.locator(".you")).to_have_text("Duvel")
    expect(page.locator("article.card h3")).to_have_text("Duvel")
    assert any("/api/search?" in url and "q=Duvel" in url for url in stub.urls)


def test_entity_query_stays_on_the_beer_list(page, stub) -> None:
    page.goto("/?entity=brewery")
    expect(page.locator("#mode-beers, #mode-breweries")).to_have_count(0)
    expect(page.locator("#chips")).to_be_visible()
    expect(page.locator("#section-title")).to_have_text("Beers")
    expect(page.locator("article.card h3").first).to_have_text("Duvel")
    assert any("/api/beers?" in url for url in stub.urls)
    assert not any("/api/breweries?" in url for url in stub.urls)


def test_facet_filters_without_a_search(page, stub) -> None:
    stub.config = config_payload(pour=True)
    page.goto("/")
    ipa = page.locator("#facets button[aria-label='IPA, 23']")
    ipa.click()
    expect(page.locator("#q")).to_have_value("")
    expect(page.locator(".you")).to_have_count(0)
    expect(ipa).to_have_attribute("aria-pressed", "true")
    expect(page.locator("article.card").filter(has_text="Duvel")).to_be_hidden()
    assert not any("/api/search?" in url for url in stub.urls)
    ipa.click()
    expect(ipa).to_have_attribute("aria-pressed", "false")
    expect(page.locator("article.card").filter(has_text="Duvel")).to_be_visible()


def test_github_links_the_repo(page, stub) -> None:
    page.goto("/")
    repo = "https://github.com/Koten-ai-org/demo_beer_sample"
    expect(page.locator("a.github-badge")).to_have_attribute("href", repo)
    expect(page.locator("a.github-hint")).to_have_attribute("href", repo)


def test_next_asks_for_the_next_page_and_a_repeat_hides_it(page, stub) -> None:
    def beers(url: str):
        if "offset=24" in url:
            # Same shape as a later page whose ids repeat page 1: no total, no next page.
            return {
                "ok": True,
                "paged": True,
                "items": [],
                "cards": [],
                "limit": 24,
                "offset": 24,
                "total": None,
                "pages": None,
                "paging": False,
                "truncated": False,
                "range_label": "0 shown",
                "path": ["find"],
            }
        return list_payload(beer_items(), paging=True, truncated=True, offset=0, total=48)

    stub.beers = beers
    page.goto("/")
    expect(page.get_by_role("button", name="Next")).to_be_visible()
    page.get_by_role("button", name="Next").click()
    expect(page.locator("#pager")).to_be_hidden()
    assert any("/api/beers?" in url and "offset=24" in url for url in stub.urls)


def test_page_query_loads_the_list_when_the_catalog_repeats(page, stub) -> None:
    stub.beers = list_payload(beer_items(), paging=False, truncated=False, offset=0, total=24)
    page.goto("/?page=2")
    expect(page.locator("article.card")).to_have_count(24)
    expect(page.locator("#pager")).to_be_hidden()
    beers = [url for url in stub.urls if "/api/beers?" in url]
    assert beers
    assert "offset=" not in beers[0]


def test_empty_state_when_a_result_has_no_name(page, stub) -> None:
    stub.beers = list_payload(
        [{"style": "IPA", "brewery": "Unnamed"}],
        paging=False,
        truncated=False,
        total=0,
    )
    page.goto("/")
    expect(page.locator(".empty")).to_have_text("No beers matched.")
    expect(page.locator("article.card")).to_have_count(0)


def test_debug_keeps_the_toggle_and_traces_only_a_pour(page, stub) -> None:
    stub.config = config_payload(pour=True)
    page.goto("/?debug=true")
    expect(page.locator("#debug-toggle")).to_be_visible()
    expect(page.locator("article.card").first).to_be_visible()
    expect(page.locator(".trace-card")).to_have_count(0)
    page.get_by_role("button", name="New chat", exact=True).click()
    expect(page.locator("article.card").first).to_be_visible()
    expect(page.locator(".trace-card")).to_have_count(0)
    assert "debug=true" in page.url
    page.locator("#q").fill("Duvel")
    page.locator("#go").click()
    expect(page.locator(".trace-card")).to_have_text("Duvel")
    assert "debug=true" in page.url
    poured = [url for url in stub.urls if "/api/search?" in url and "q=Duvel" in url]
    assert poured
    assert "debug=true" in poured[-1]


def test_layout_at_desktop_and_mobile(page, browser, base_url, stub) -> None:
    page.goto("/")
    expect(page.locator("article.card").first).to_be_visible()
    desktop = page.locator(".cards").evaluate(
        "el => getComputedStyle(el).gridTemplateColumns"
    )
    assert len(desktop.split()) == 4
    assert page.locator(".search-row").evaluate(
        "el => getComputedStyle(el).flexDirection"
    ) == "row"
    image = page.locator(".stage").evaluate(
        "el => getComputedStyle(el, '::before').backgroundImage"
    )
    assert "hero.jpg" in image

    mobile = browser.new_context(
        viewport={"width": 390, "height": 844},
        base_url=base_url,
    )
    try:
        narrow = mobile.new_page()
        stub.install(narrow)
        narrow.goto("/")
        expect(narrow.locator("article.card").first).to_be_visible()
        columns = narrow.locator(".cards").evaluate(
            "el => getComputedStyle(el).gridTemplateColumns"
        )
        assert len(columns.split()) == 1
        assert narrow.locator(".search-row").evaluate(
            "el => getComputedStyle(el).flexDirection"
        ) == "column"
    finally:
        mobile.close()


def test_tile_opens_the_beer_and_its_brewery(page, stub) -> None:
    items = beer_items()
    items[0]["id"] = "n_duvel"
    stub.beers = list_payload(items)
    page.goto("/")
    duvel = page.locator("article.card").filter(has_text="Duvel")
    duvel.get_by_role("button", name="Open Duvel").click()
    sheet = page.locator("#sheet")
    expect(sheet).to_be_visible()
    expect(sheet).to_contain_text("Duvel")
    expect(sheet).to_contain_text("Belgian Strong Ale")
    expect(sheet).to_contain_text("8.5% ABV")
    expect(sheet).to_contain_text("A golden Belgian ale.")
    expect(sheet.locator(".sheet-brewery")).to_contain_text("Duvel Moortgat")
    expect(sheet.locator(".sheet-place")).to_have_text("Breendonk, Antwerp, Belgium")
    expect(sheet).not_to_contain_text("IBU")
    expect(sheet).not_to_contain_text("SRM")
    expect(page.locator(".trace-card")).to_have_count(0)
    assert any("/api/beer/n_duvel" in url for url in stub.urls)
    page.locator("#sheet .sheet-close").click()
    expect(sheet).to_be_hidden()
    duvel.get_by_role("button", name="Open Duvel").click()
    expect(sheet).to_be_visible()
    page.keyboard.press("Escape")
    expect(sheet).to_be_hidden()
    page.get_by_role("heading", name="Sample Beer 2", exact=True).click()
    assert sum(1 for url in stub.urls if "/api/beer/" in url) == 2
