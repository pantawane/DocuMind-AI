# DocuMind browser and API tests

Run from the repository root with Python 3.12.

~~~sh
python -m pip install -r tests/e2e/requirements.txt
python -m playwright install chromium
python -m pytest tests/e2e -v
~~~

The default target is the deployed DocuMind demo. To test a running local instance, append `--base-url http://127.0.0.1:8000`. Append `--headed` to watch Chromium.

| Case | What the test checks |
| --- | --- |
| Empty chat | Submitting an empty form focuses the required field and leaves the conversation unchanged. |
| Missing attachment | Clicking **Index Document** with no file shows **Choose a file first.** |
| Invalid API input | The real chat endpoint returns HTTP 422 and identifies the one-character question as too short. |
| Live greeting | The browser sends the expected JSON and receives HTTP 200. The page displays the answer, source, and trace returned by the API. This sends one greeting through the configured model and writes a normal audit entry. |
| Retry after an outage | Playwright simulates HTTP 503 and a successful retry. The page shows the error, re-enables submission, then displays the answer and citation. |
