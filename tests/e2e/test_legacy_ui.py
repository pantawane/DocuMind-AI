"""Isolated browser regressions for the unserved pilot script, never the live app."""

from pathlib import Path

import pytest
from playwright.sync_api import Page, Route, expect


@pytest.fixture
def app(page: Page) -> Page:
    # Supply only the DOM the retired script needs. No requests reach a server.
    page.route("**/*", lambda route: route.abort())
    page.route("http://127.0.0.1/", lambda route: route.fulfill(content_type="text/html", body="""
        <div id="chat"></div><div id="trace"></div><div id="sourceUsed"></div>
        <form id="chatForm">
            <textarea id="question" placeholder="Ask an IT support question..." required></textarea>
            <button>Ask Agent</button>
        </form>
        <button id="openUpload">+ Add Company Document</button>
        <style>.hidden { display: none; }</style>
        <div id="uploadModal" class="hidden">
            <button id="closeUpload">Close</button><input id="fileInput" type="file">
            <input id="adminKey"><button id="uploadBtn">Index Document</button>
            <div id="uploadStatus"></div>
        </div>
    """))
    page.goto("http://127.0.0.1/")
    page.add_script_tag(path=Path(__file__).resolve().parents[2] / "static/js/app.js")
    return page


def test_empty_question_is_blocked_by_the_form(app: Page):
    question = app.get_by_placeholder("Ask an IT support question...")
    submit = app.get_by_role("button", name="Ask Agent")
    submit.click()
    expect(question).to_be_focused()
    assert question.evaluate("el => el.validity.valueMissing") is True
    question.fill("   ")
    submit.click()
    expect(app.locator("#chat .user")).to_have_count(0)


def test_upload_requires_a_file(app: Page):
    app.get_by_role("button", name="+ Add Company Document").click()
    app.get_by_role("button", name="Index Document").click()
    expect(app.locator("#uploadStatus")).to_have_text("Choose a file first.")


def test_greeting_renders_a_mocked_answer(app: Page):
    question = "Hello!"
    result = {
        "answer": "How can I help?",
        "source_used": "direct",
        "trace": ["Direct response"],
        "citations": [],
        "rewritten_query": question,
    }
    app.route("**/api/chat", lambda route: route.fulfill(json=result))
    app.get_by_placeholder("Ask an IT support question...").fill(question)
    with app.expect_response("**/api/chat") as pending:
        app.get_by_role("button", name="Ask Agent").click()
    response = pending.value
    assert response.request.method == "POST"
    assert response.request.post_data_json == {"question": question}
    expect(app.locator("#chat .user .bubble")).to_have_text(question)
    expect(app.locator("#chat .assistant .bubble").last).to_contain_text(result["answer"])
    expect(app.locator("#chat .citations")).to_have_count(0)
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
