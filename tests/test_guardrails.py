"""Regression tests for :mod:`app.guardrails.upload_guardrails`.

Settings are injected as plain namespaces, so no real configuration or
environment secrets are involved.
"""

import tempfile
import unittest
from http import HTTPStatus
from pathlib import Path
from types import SimpleNamespace

from fastapi import HTTPException

from app.guardrails.upload_guardrails import (
    ensure_upload_destination_is_new,
    normalize_upload_filename,
    validate_upload_content,
    validate_ingest_access,
)


def settings_with(**overrides):
    base = SimpleNamespace(admin_api_key="configured-secret", max_upload_mb=25)
    base.__dict__.update(overrides)
    return base


class IngestAccessTests(unittest.TestCase):
    def test_upload_is_disabled_without_an_admin_key(self):
        with self.assertRaises(HTTPException) as raised:
            validate_ingest_access("", settings_with(admin_api_key=""))
        self.assertEqual(raised.exception.status_code, HTTPStatus.SERVICE_UNAVAILABLE)

    def test_upload_rejects_an_invalid_admin_key(self):
        with self.assertRaises(HTTPException) as raised:
            validate_ingest_access("wrong-secret", settings_with(admin_api_key="configured-secret"))
        self.assertEqual(raised.exception.status_code, HTTPStatus.UNAUTHORIZED)

    def test_upload_accepts_a_valid_admin_key(self):
        # Should not raise.
        validate_ingest_access("configured-secret", settings_with(admin_api_key="configured-secret"))


class UploadContentTests(unittest.TestCase):
    def test_upload_rejects_content_over_the_configured_limit(self):
        content = b"x" * (1024 * 1024 + 1)
        with self.assertRaises(HTTPException) as raised:
            validate_upload_content(content, settings_with(max_upload_mb=1))
        self.assertEqual(raised.exception.status_code, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)

    def test_upload_rejects_empty_content(self):
        with self.assertRaises(HTTPException) as raised:
            validate_upload_content(b"", settings_with(max_upload_mb=25))
        self.assertEqual(raised.exception.status_code, HTTPStatus.BAD_REQUEST)

    def test_upload_accepts_content_under_the_limit(self):
        validate_upload_content(b"x" * 100, settings_with(max_upload_mb=1))


class FilenameNormalizationTests(unittest.TestCase):
    def test_filename_is_normalized_and_type_checked(self):
        self.assertEqual(normalize_upload_filename(r"C:\private\policy.md"), "policy.md")
        with self.assertRaises(HTTPException) as raised:
            normalize_upload_filename("policy.exe")
        self.assertEqual(raised.exception.status_code, HTTPStatus.BAD_REQUEST)


class DestinationTests(unittest.TestCase):
    def test_duplicate_upload_destination_is_rejected(self):
        with tempfile.TemporaryDirectory() as upload_dir:
            destination = Path(upload_dir, "policy.md")
            destination.write_text("old policy", encoding="utf-8")
            with self.assertRaises(HTTPException) as raised:
                ensure_upload_destination_is_new(destination)
            self.assertEqual(raised.exception.status_code, HTTPStatus.CONFLICT)

    def test_new_upload_destination_is_accepted(self):
        with tempfile.TemporaryDirectory() as upload_dir:
            destination = Path(upload_dir, "new-policy.md")
            ensure_upload_destination_is_new(destination)  # should not raise


if __name__ == "__main__":
    unittest.main()
