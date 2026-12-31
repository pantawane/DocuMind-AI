"""DocuMind browser and HTTP regression tests. See README.md to run."""

import pytest
from playwright.sync_api import Page, expect


@pytest.fixture
def app(page: Page, base_url: str) -> Page:
    page.goto(base_url, wait_until="domcontentloaded", timeout=120_000)
    return page


def test_disabled_preview(app: Page):
    expect(app.get_by_text("Chat and uploads are disabled")).to_be_visible()
    expect(app.get_by_role("button", name="+ Add Company Document")).to_be_disabled()
    expect(app.get_by_role("button", name="Ask Agent")).to_be_disabled()
    expect(app.locator('input[type="password"],input[type="file"]')).to_have_count(0)


@pytest.mark.parametrize("path", ["chat", "ingest"])
def test_authentication_precedes_parsing(page: Page, base_url: str, path: str):
    response = page.request.post(
        f"{base_url.rstrip('/')}/api/{path}", data={"question": "x"},
        headers={"X-Admin-Key": "retired-pilot"},
    )
    assert response.status == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert "no-store" in response.headers["cache-control"]
