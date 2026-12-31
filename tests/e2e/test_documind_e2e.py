"""Browser and HTTP checks for the local, disabled DocuMind preview."""

import re

import pytest
from playwright.sync_api import Page, Route, expect


@pytest.fixture(scope="session")
def local_url(base_url: str | None) -> str:
    if not base_url or not re.fullmatch(r"http://(?:127\.0\.0\.1|localhost)(?::[0-9]+)?/?", base_url):
        pytest.fail("Use a loopback HTTP origin, e.g. --base-url http://127.0.0.1:8080")
    return base_url.rstrip("/")


def test_disabled_preview(page: Page, local_url: str):
    def same_origin(route: Route):
        if route.request.url.startswith(local_url + "/"):
            route.continue_()
        else:
            route.abort()

    page.context.route("**/*", same_origin)
    page.goto(local_url, wait_until="domcontentloaded")
    expect(page.get_by_text("Chat and uploads are disabled")).to_be_visible()
    expect(page.get_by_role("button", name="+ Add Company Document")).to_be_disabled()
    expect(page.get_by_role("button", name="Ask Agent")).to_be_disabled()
    expect(page.get_by_placeholder("Ask an IT support question...")).to_be_disabled()
    expect(page.locator(".example:enabled")).to_have_count(0)
    expect(page.locator('input[type="password"],input[type="file"],script')).to_have_count(0)
    expect(page.locator("#chat .user")).to_have_count(0)
    expect(page.locator("#trace")).to_have_text("No request yet.")


@pytest.mark.parametrize("path", ["chat", "ingest"])
@pytest.mark.parametrize(
    "headers", [{}, {"X-Admin-Key": "retired-pilot"}], ids=["anonymous", "legacy-key"],
)
def test_authentication_precedes_parsing(page: Page, local_url: str, path: str, headers: dict):
    response = page.request.post(
        f"{local_url}/api/{path}", data={"question": "x"}, headers=headers, max_redirects=0,
    )
    assert response.status == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert "no-store" in response.headers["cache-control"]
    assert response.json() == {"detail": "Invalid or missing access token"}
