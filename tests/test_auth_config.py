"""Regression tests for :class:`app.core.config.AuthSettings`.

No real credentials are used and no network calls are made: every case
constructs settings from placeholder literals and asserts validation,
derived-URL behaviour and fail-closed error handling.
"""

import os
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from app.core.config import (
    BASE_DIR,
    AuthSettings,
    get_auth_settings,
    ConfigurationError,
    require_auth_configured,
)

_PROJECT_URL = "https://your-project-ref.supabase.co"
_ISSUER = _PROJECT_URL + "/auth/v1"
_JWKS_URL = _PROJECT_URL + "/auth/v1/.well-known/jwks.json"


def _auth_settings(**overrides):
    """Build AuthSettings from explicit placeholders so .env contents cannot
    affect the assertion. Fields not passed are valid defaults."""
    fields = dict(
        supabase_project_url=_PROJECT_URL,
        supabase_jwt_issuer=_ISSUER,
        supabase_jwt_audience="authenticated",
        supabase_jwt_algorithm="ES256",
        supabase_jwks_url=_JWKS_URL,
        auth_http_timeout=10,
        auth_jwks_cache_seconds=900,
    )
    fields.update(overrides)
    return AuthSettings(_env_file=None, **fields)


class IsolatedAuthTest(unittest.TestCase):
    def setUp(self):
        environment = patch.dict(os.environ, {}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        get_auth_settings.cache_clear()
        self.addCleanup(get_auth_settings.cache_clear)


class AuthSettingsDefaultsTests(IsolatedAuthTest):
    def test_defaults_are_offline_safe_and_not_configured(self):
        settings = AuthSettings(_env_file=None)
        self.assertFalse(settings.is_configured)
        self.assertEqual(settings.supabase_jwks_url, "")
        self.assertEqual(settings.supabase_jwt_algorithm, "ES256")
        self.assertEqual(settings.auth_http_timeout, 10)
        self.assertEqual(settings.auth_jwks_cache_seconds, 900)

    def test_configured_settings_derive_trusted_urls_from_project_url(self):
        settings = _auth_settings(
            supabase_jwt_issuer="", supabase_jwks_url=""
        )
        self.assertTrue(settings.is_configured)
        self.assertEqual(settings.supabase_jwt_issuer, _ISSUER)
        self.assertEqual(settings.supabase_jwks_url, _JWKS_URL)

    def test_example_disables_auth(self):
        settings = AuthSettings(_env_file=BASE_DIR / ".env.example")
        self.assertFalse(settings.is_configured)
        self.assertEqual(settings.supabase_jwt_algorithm, "ES256")

    def test_project_origin_normalization(self):
        settings = AuthSettings(_env_file=None, supabase_project_url="https://TEST.invalid:8443/")
        self.assertEqual(settings.supabase_jwt_issuer, "https://test.invalid:8443/auth/v1")
        self.assertEqual(settings.supabase_jwks_url, settings.supabase_jwt_issuer + "/.well-known/jwks.json")

    def test_algorithm_is_normalised_uppercase(self):
        settings = _auth_settings(supabase_jwt_algorithm="es256")
        self.assertEqual(settings.supabase_jwt_algorithm, "ES256")


class AuthSettingsValidationTests(IsolatedAuthTest):
    def test_project_url_must_use_https(self):
        with self.assertRaises(ValidationError):
            _auth_settings(supabase_project_url="http://your-project-ref.supabase.co")

    def test_project_url_must_be_an_origin(self):
        with self.assertRaises(ValidationError):
            _auth_settings(supabase_project_url=_PROJECT_URL + "/auth/v1")

    def test_project_url_must_not_embed_credentials(self):
        with self.assertRaises(ValidationError):
            _auth_settings(supabase_project_url="https://user:pass@your-project-ref.supabase.co")

    def test_issuer_must_use_https(self):
        with self.assertRaises(ValidationError):
            _auth_settings(supabase_jwt_issuer="http://your-project-ref.supabase.co/auth/v1")

    def test_jwks_url_must_use_https(self):
        with self.assertRaises(ValidationError):
            _auth_settings(supabase_jwks_url="http://your-project-ref.supabase.co/auth/v1/.well-known/jwks.json")

    def test_issuer_must_share_project_origin(self):
        with self.assertRaises(ValidationError):
            _auth_settings(supabase_jwt_issuer="https://other-project-ref.supabase.co/auth/v1")

    def test_jwks_url_must_share_project_origin(self):
        with self.assertRaises(ValidationError):
            _auth_settings(
                supabase_jwks_url="https://other-project-ref.supabase.co/auth/v1/.well-known/jwks.json"
            )

    def test_jwks_url_requires_project_url(self):
        with self.assertRaises(ValidationError):
            AuthSettings(
                _env_file=None,
                supabase_project_url="",
                supabase_jwks_url=_JWKS_URL,
                supabase_jwt_algorithm="ES256",
            )

    def test_signing_algorithm_must_be_trusted(self):
        with self.assertRaises(ValidationError):
            _auth_settings(supabase_jwt_algorithm="RS256")
        with self.assertRaises(ValidationError):
            _auth_settings(supabase_jwt_algorithm="HS256")
        with self.assertRaises(ValidationError):
            _auth_settings(supabase_jwt_algorithm="none")

    def test_audience_is_required_when_auth_is_configured(self):
        with self.assertRaises(ValidationError):
            _auth_settings(supabase_jwt_audience="")

    def test_require_authenticated_audience(self):
        for audience in ("anon", "service_role", "other"):
            with self.subTest(audience=audience), self.assertRaises(ValidationError):
                _auth_settings(supabase_jwt_audience=audience)

    def test_issuer_requires_project_url(self):
        with self.assertRaises(ValidationError):
            AuthSettings(_env_file=None, supabase_jwt_issuer=_ISSUER)

    def test_strict_endpoint_validation(self):
        for field, url in (("supabase_project_url", _PROJECT_URL),
                           ("supabase_jwt_issuer", _ISSUER),
                           ("supabase_jwks_url", _JWKS_URL)):
            for bad in (url + "?", url + "#", url + "?token=secret", url + "#fragment",
                        url + "/other", url + ";params", " " + url, url + "\n",
                        url.replace("https://", "https://user:pass@"),
                        url.replace("https://", "https://@"),
                        url.replace("https://", "https://\t"),
                        url.replace(".co", ".co:0"), url.replace(".co", ".co:"),
                        url.replace(".co", ".co:65536"), url.replace(".co", ".co:SECRET_PORT")):
                with self.subTest(field=field, bad=bad):
                    with self.assertRaises(ValidationError) as raised:
                        _auth_settings(**{field: bad})
                    self.assertNotIn("SECRET_PORT", str(raised.exception))

    def test_invalid_project_hosts(self):
        for host in ("bad..host", "-bad.host", "bad host", "bad\\host", "[SECRET_HOST",
                     "bad%20host", "bad\x00host", "host:", "256.1.1.1"):
            with self.subTest(host=host):
                with self.assertRaises(ValidationError) as raised:
                    AuthSettings(_env_file=None, supabase_project_url="https://" + host)
                self.assertNotIn("SECRET_HOST", str(raised.exception))

    def test_http_timeout_bounds(self):
        with self.assertRaises(ValidationError):
            _auth_settings(auth_http_timeout=0)
        with self.assertRaises(ValidationError):
            _auth_settings(auth_http_timeout=301)
        _auth_settings(auth_http_timeout=1)
        _auth_settings(auth_http_timeout=300)

    def test_jwks_cache_duration_bounds(self):
        with self.assertRaises(ValidationError):
            _auth_settings(auth_jwks_cache_seconds=30)
        with self.assertRaises(ValidationError):
            _auth_settings(auth_jwks_cache_seconds=86401)
        _auth_settings(auth_jwks_cache_seconds=60)
        _auth_settings(auth_jwks_cache_seconds=86400)

    def test_validation_errors_do_not_leak_input_values(self):
        bad_url = "http://evil.example.invalid/secret-path"
        try:
            _auth_settings(supabase_project_url=bad_url)
        except ValidationError as exc:
            self.assertNotIn(bad_url, str(exc))
            self.assertNotIn("evil", str(exc))
        else:
            self.fail("expected ValidationError")


class FailClosedTests(IsolatedAuthTest):
    def test_require_auth_configured_raises_when_missing(self):
        with self.assertRaises(ConfigurationError) as raised:
            require_auth_configured(AuthSettings(_env_file=None))
        error = raised.exception
        self.assertEqual(error.error_code, "auth.not_configured")
        self.assertEqual(error.status_code, 503)
        self.assertIn("SUPABASE_PROJECT_URL", error.message)
        self.assertIn("not configured", error.message)

    def test_require_auth_configured_passes_when_configured(self):
        self.assertIsNone(require_auth_configured(_auth_settings()))

    def test_require_auth_configured_defaults_to_cached_settings(self):
        with patch.dict(AuthSettings.model_config, {"env_file": None}):
            with self.assertRaises(ConfigurationError):
                require_auth_configured()
            os.environ["SUPABASE_PROJECT_URL"] = _PROJECT_URL
            with self.assertRaises(ConfigurationError):
                require_auth_configured()
            get_auth_settings.cache_clear()
            self.assertIsNone(require_auth_configured())
            del os.environ["SUPABASE_PROJECT_URL"]
            self.assertIsNone(require_auth_configured())


if __name__ == "__main__":
    unittest.main()
