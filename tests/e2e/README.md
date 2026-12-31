# DocuMind browser and API tests

Run from the repository root. Start the local preview with `python run.py` in
the application environment with development settings. No production credentials,
model provider or database are needed for these checks.

In a second terminal, use Python 3.12 for Playwright.

```sh
python -m pip install -r tests/e2e/requirements.txt
python -m playwright install chromium
python -m pytest tests/e2e -v
```

The default is `http://127.0.0.1:8080`. For another local port, append
`--base-url http://127.0.0.1:8000`. The preview tests accept only HTTP origins
on `127.0.0.1` or `localhost`. Append `--headed` to watch Chromium.

## Current application

`test_documind_e2e.py` checks the real local preview and API.

- Chat, examples and uploads are disabled. The preview has no script, password
  or file input, user message or active trace.
- Anonymous requests and requests with only the retired `X-Admin-Key` receive
  HTTP 401 from both `/api/chat` and `/api/ingest` before payload validation.
  The tests check the Bearer challenge, generic error and no-store directive.

Run `python -m integration offline` in the application environment for the
authorized cases in [test_api_auth.py](../test_api_auth.py). With a simulated
active organization membership, a one-character question returns a generic 422.
Valid chat requests return 503 until permission-aware retrieval is available.
Ingestion requires a current session and a KB or organization administrator.
Valid upload envelopes return 503 before file processing until secure ingestion
is available.

## Isolated pilot UI

The application does not serve `static/js/app.js`. `test_legacy_ui.py` loads that
script from disk into a minimal test page. Playwright intercepts the page and
chat responses and blocks all other requests. These tests cover empty and
whitespace-only questions, missing attachments, greeting request and response
rendering, and retry after a simulated 503 with a citation, source and trace.
They do not exercise live chat, uploads or model output.

Run these checks alone without a server using
`python -m pytest tests/e2e/test_legacy_ui.py -v`.
