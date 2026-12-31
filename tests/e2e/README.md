# DocuMind browser and API tests

Start the local preview with `python run.py`. In a second terminal, run these
commands from the repository root with Python 3.12.

~~~sh
python -m pip install -r tests/e2e/requirements.txt
python -m playwright install chromium
python -m pytest tests/e2e -v --base-url http://127.0.0.1:8080
~~~

Keep the local URL override. Omitting it selects the deployed demo configured
in `pytest.ini`. Append `--headed` to watch Chromium.

| Case | What the test checks |
| --- | --- |
| Disabled preview | Chat and upload buttons are disabled. No password or file inputs appear. |
| Chat and ingestion | Both endpoints reject a legacy admin key before parsing the payload. Each returns HTTP 401 with a Bearer challenge and a no-store cache directive. |
