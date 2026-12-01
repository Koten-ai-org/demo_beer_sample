"""Shared waits for the live and Pour suites."""

from __future__ import annotations


def expect_settled(page, timeout: int = 60_000) -> None:
    """Wait until a list or Pour finishes, and fail when the page shows an error."""
    page.wait_for_function(
        """() => {
          const meta = document.querySelector('#meta');
          if (!meta) return false;
          const text = meta.textContent || '';
          return text.length > 0 && !text.startsWith('Pouring');
        }""",
        timeout=timeout,
    )
    text = page.locator("#meta").inner_text()
    if text.startswith("Error:"):
        raise AssertionError(text)


def expect_cards(page, timeout: int = 60_000) -> None:
    page.wait_for_function(
        """() => {
          const meta = document.querySelector('#meta');
          if (document.querySelector('article.card')) return true;
          if (document.querySelector('.empty')) return true;
          return !!(meta && meta.textContent.startsWith('Error:'));
        }""",
        timeout=timeout,
    )
    if page.locator("article.card").count() == 0:
        raise AssertionError(page.locator("#meta").inner_text())
