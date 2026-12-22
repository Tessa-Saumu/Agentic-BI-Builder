"""The north-star journey's conversation, restart and curation in Edge."""
import pytest

from tests.e2e.support import Journey, UK
from tests.test_exploration_ui import browser, current, page, server, sync_api, upload  # noqa: F401
from tests.e2e.support import SALES

expect = sync_api.expect


def follow_up(page, message):
    before = page.locator("#tree button").count()
    page.fill("#message", message)
    page.click("#ask button")
    expect(page.locator("#tree button")).to_have_count(before + 1, timeout=15000)


def test_north_star_conversation_in_the_browser(page, tmp_path):  # noqa: F811
    upload(page, tmp_path, SALES)
    page.click("#tree button >> text=Revenue by month")
    for message in ("only the UK", "revenue per order", "compare with Germany",
                    "find anomalies"):
        follow_up(page, message)
    expect(page.locator("main tbody tr")).to_have_count(len(UK))
