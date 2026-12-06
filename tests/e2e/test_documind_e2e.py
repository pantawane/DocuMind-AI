"""DocuMind browser and HTTP regression tests. See README.md to run."""

import pytest
from playwright.sync_api import Page, Route, expect


@pytest.fixture
def app(page: Page, base_url: str) -> Page:
    page.goto(base_url, wait_until="domcontentloaded", timeout=120_000)
    return page


def test_empty_question_is_blocked_by_the_form(app: Page):
    question = app.get_by_role("textbox", name="Ask an IT support question...")
    app.get_by_role("button", name="Ask Agent").click()
    expect(question).to_be_focused()
    assert question.evaluate("el => el.validity.valueMissing") is True
    expect(app.locator("#chat .user")).to_have_count(0)


def test_upload_requires_a_file(app: Page):
    app.get_by_role("button", name="+ Add Company Document").click()
    app.get_by_role("button", name="Index Document").click()
    expect(app.locator("#uploadStatus")).to_have_text("Choose a file first.")


def test_api_rejects_one_character_question(page: Page, base_url: str):
    response = page.request.post(
        f"{base_url.rstrip('/')}/api/chat", data={"question": "x"}, timeout=120_000
    )
    assert response.status == 422
    errors = response.json()["detail"]
    assert any(
        error["loc"] == ["body", "question"] and error["type"] == "string_too_short"
        for error in errors
    ), errors


def test_live_greeting_renders_the_api_answer(app: Page):
    question = "Hello!"
    app.get_by_placeholder("Ask an IT support question...").fill(question)
    with app.expect_response("**/api/chat", timeout=120_000) as pending:
        app.get_by_role("button", name="Ask Agent").click()
    response = pending.value
    assert response.request.method == "POST"
    assert response.request.post_data_json == {"question": question}
    assert response.status == 200, f"Chat returned HTTP {response.status}"
    result = response.json()
    assert isinstance(result["answer"], str) and result["answer"].strip()
    assert result["source_used"] == "direct"
    assert isinstance(result["trace"], list) and result["trace"]
    assert all(isinstance(step, str) and step.strip() for step in result["trace"])
    assert result["citations"] == []
    expect(app.locator("#chat .user .bubble")).to_have_text(question)
    expect(app.locator("#chat .assistant .bubble").last).to_contain_text(result["answer"])
    expect(app.locator("#sourceUsed")).to_have_text("direct")
    expect(app.locator("#trace .trace-item")).to_have_text(result["trace"])


def test_user_can_retry_after_a_simulated_outage(app: Page):
    question = "Where is the VPN guide?"
    requests = []

    def respond(route: Route):
        requests.append(route.request.post_data_json)
        if len(requests) == 1:
            route.fulfill(status=503, json={"detail": "Temporarily unavailable"})
            return
        route.fulfill(json={
            "answer": "Open the VPN setup guide.",
            "source_used": "private_kb",
            "trace": ["Retrieved the VPN guide"],
            "citations": [{"title": "VPN setup guide", "url": "", "type": "private_kb"}],
            "rewritten_query": question,
        })

    app.route("**/api/chat", respond)
    field = app.get_by_placeholder("Ask an IT support question...")
    submit = app.get_by_role("button", name="Ask Agent")
    field.fill(question)
    submit.click()
    expect(app.locator("#chat .assistant .bubble").last).to_have_text(
        "Error: Temporarily unavailable"
    )
    expect(app.locator("#sourceUsed")).to_have_text("Error")
    expect(submit).to_be_enabled()

    field.fill(question)
    submit.click()
    reply = app.locator("#chat .assistant .bubble").last
    expect(reply).to_contain_text("Open the VPN setup guide.")
    expect(reply.locator(".citations")).to_contain_text("VPN setup guide")
    expect(app.locator("#sourceUsed")).to_have_text("private_kb")
    expect(app.locator("#trace .trace-item")).to_have_text(["Retrieved the VPN guide"])
    assert requests == [{"question": question}, {"question": question}]
