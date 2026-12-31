"""Regression tests for :mod:`app.core.config`.

No real secrets are used: settings are constructed with placeholder literals
and validation is exercised through the model validators.
"""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from pydantic import ValidationError

from app.core.config import Settings


class SettingsTests(unittest.TestCase):
    def test_chunk_defaults_match_original_hardcoded_values(self):
        settings = Settings()
        self.assertEqual(settings.chunk_size, 900)
        self.assertEqual(settings.chunk_overlap, 120)

    def test_top_k_and_max_retries_have_safe_defaults(self):
        settings = Settings()
        self.assertEqual(settings.top_k, 4)
        self.assertEqual(settings.max_retries, 1)

    def test_timeouts_are_configurable_seconds(self):
        settings = Settings(groq_timeout=10, tavily_timeout=5, pinecone_timeout=20)
        self.assertEqual((settings.groq_timeout, settings.tavily_timeout, settings.pinecone_timeout), (10, 5, 20))

    def test_settings_construct_without_provider_keys_no_startup_validation(self):
        # Provider API keys are optional at load: constructing settings without
        # them must not raise. Each provider validates its key when used.
        settings = Settings(groq_api_key="", tavily_api_key="", pinecone_api_key="")
        self.assertEqual(settings.groq_api_key, "")
        self.assertEqual(settings.tavily_api_key, "")
        self.assertEqual(settings.pinecone_api_key, "")

    def test_top_k_must_be_positive(self):
        with self.assertRaises(ValidationError):
            Settings(top_k=0)
        with self.assertRaises(ValidationError):
            Settings(top_k=-3)
        # Positive values are accepted.
        Settings(top_k=1)
        Settings(top_k=10)

    def test_max_retries_must_be_bounded(self):
        with self.assertRaises(ValidationError):
            Settings(max_retries=11)
        with self.assertRaises(ValidationError):
            Settings(max_retries=-1)
        # Bounded range is accepted.
        Settings(max_retries=0)
        Settings(max_retries=10)

    def test_chunk_overlap_must_be_less_than_chunk_size(self):
        with self.assertRaises(ValidationError):
            Settings(chunk_size=900, chunk_overlap=900)
        with self.assertRaises(ValidationError):
            Settings(chunk_size=100, chunk_overlap=150)
        # Overlap below chunk size is accepted.
        Settings(chunk_size=900, chunk_overlap=120)
        Settings(chunk_size=100, chunk_overlap=99)

    def test_chunk_defaults_satisfy_overlap_constraint(self):
        settings = Settings()
        self.assertLess(settings.chunk_overlap, settings.chunk_size)


if __name__ == "__main__":
    unittest.main()
