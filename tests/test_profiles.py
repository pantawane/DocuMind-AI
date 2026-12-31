"""Offline tests for profile provisioning (Phase 4.5).

No database, network or credentials are used: the repository and service are
exercised with a fake in-memory session that emulates PostgreSQL
``INSERT ... ON CONFLICT (id) DO NOTHING`` semantics, and the API layer is
tested with mocked services.
"""

import threading
import time
import unittest
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4

import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.deps import get_authenticated_principal
from app.api.exceptions import register_exception_handlers
from app.api.routes import router
from app.auth.tokens import AuthenticatedPrincipal
from app.core.config import AuthSettings
from app.core.exceptions import AuthorizationError, ValidationError
from app.db.postgres import DatabaseError
from app.db.models.profile import Profile
from app.repositories.profile_repository import ProfileRepository
from app.services.profiles import ProfileService, validate_display_name

_USER_ID = uuid4()
_PRINCIPAL = AuthenticatedPrincipal(_USER_ID)
_CREATED_AT = datetime(2026, 12, 30, 12, 0, 0, tzinfo=timezone.utc)


class _FakeResult:
    def __init__(self, rowcount: int) -> None:
        self.rowcount = rowcount


class _FakeSession:
    """In-memory session emulating INSERT ... ON CONFLICT (id) DO NOTHING.

    A shared lock serialises statements so concurrent calls behave as if the
    database performed the conflict check atomically.
    """

    def __init__(
        self,
        store: dict[str, Profile],
        lock: threading.Lock,
        insert_calls: list,
    ) -> None:
        self._store = store
        self._lock = lock
        self._insert_calls = insert_calls
        self.updates = 0
        self.executed: list = []

    def execute(self, statement, params=None, **kwargs):
        sql = str(statement)
        self.executed.append(sql)
        with self._lock:
            if "ON CONFLICT" in sql:
                self._insert_calls.append(str(params["id"]) if params else "")
                pid = str(params["id"]) if params else ""
                if pid not in self._store:
                    # The server default makes newly provisioned profiles active.
                    self._store[pid] = Profile(id=UUID(pid), active=True, created_at=_CREATED_AT)
                return _FakeResult(1)
            if sql.strip().upper().startswith("UPDATE"):
                self.updates += 1
                pid = str(params["id"]) if params else ""
                if pid in self._store and ("AND active" not in sql or self._store[pid].active):
                    self._store[pid].display_name = params["name"]
                    return _FakeResult(1)
                return _FakeResult(0)
        return _FakeResult(0)

    def get(self, cls, ident, *, populate_existing=False):
        return self._store.get(str(ident))

    def flush(self) -> None:
        return None

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        return None


@contextmanager
def _fake_session_scope(store, lock, insert_calls):
    session = _FakeSession(store, lock, insert_calls)
    try:
        yield session
    finally:
        session.close()


def _make_service(store, lock, insert_calls):
    repository = ProfileRepository(
        session_scope=lambda: _fake_session_scope(store, lock, insert_calls)
    )
    return ProfileService(repository=repository)


class ProfileRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.store: dict[str, Profile] = {}
        self.lock = threading.Lock()
        self.insert_calls: list = []
        self.service = _make_service(self.store, self.lock, self.insert_calls)

    def test_provision_issues_postgresql_conflict_sql(self):
        session = _FakeSession(self.store, self.lock, self.insert_calls)
        profile = ProfileRepository(lambda: nullcontext(session)).create_if_absent(_USER_ID)

        self.assertEqual(profile.id, _USER_ID)
        self.assertTrue(profile.active)
        self.assertEqual(len(self.store), 1)
        self.assertEqual(self.insert_calls, [str(_USER_ID)])
        self.assertTrue(any("ON CONFLICT (id) DO NOTHING" in sql for sql in session.executed))

    def test_provision_creates_profile_from_verified_subject(self):
        profile = self.service.provision_profile(_PRINCIPAL)

        self.assertEqual(profile.id, _USER_ID)
        self.assertTrue(profile.active)
        self.assertIsNone(profile.display_name)
        self.assertEqual(len(self.store), 1)
        self.assertEqual(self.insert_calls, [str(_USER_ID)])

    def test_provision_is_idempotent_for_existing_profile(self):
        first = self.service.provision_profile(_PRINCIPAL)
        second = self.service.provision_profile(_PRINCIPAL)

        self.assertIs(second, first)
        self.assertEqual(len(self.store), 1)
        # The conflict-checked statement runs once per call; the database
        # inserts only one physical row.
        self.assertEqual(self.insert_calls, [str(_USER_ID), str(_USER_ID)])

    def test_concurrent_provisioning_creates_one_row(self):
        results: list = []
        errors: list = []

        def call() -> None:
            try:
                results.append(self.service.provision_profile(_PRINCIPAL))
            except Exception as exc:  # no concurrent caller may fail
                errors.append(exc)

        threads = [threading.Thread(target=call) for _ in range(10)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])
        # Exactly one profile row exists despite ten simultaneous first logins.
        self.assertEqual(len(self.store), 1)
        profile, = self.store.values()
        self.assertTrue(profile.active)
        # Every caller received the same row.
        self.assertEqual([result.id for result in results], [_USER_ID] * 10)
        self.assertEqual(len({id(result) for result in results}), 1)

    def test_transaction_local_identity(self):
        session = Mock()
        ProfileRepository(lambda: nullcontext(session)).get(_USER_ID)
        statement, params = session.execute.call_args.args
        self.assertIn("set_config('app.current_profile_id', :uid, true)", str(statement))
        self.assertIn("set_config('app.current_organization_id', '', true)", str(statement))
        self.assertIn("set_config('app.profile_only', '1', true)", str(statement))
        self.assertEqual(params, {"uid": str(_USER_ID)})

    def test_missing_row_after_insert_is_database_error(self):
        session = Mock()
        session.get.return_value = None
        with self.assertRaises(DatabaseError) as caught:
            ProfileRepository(lambda: nullcontext(session)).create_if_absent(_USER_ID)
        self.assertEqual(caught.exception.status_code, 503)

    def test_inactive_profile_remains_inactive(self):
        self.store[str(_USER_ID)] = Profile(
            id=_USER_ID, display_name="Former employee", active=False
        )

        with self.assertRaises(AuthorizationError):
            self.service.provision_profile(_PRINCIPAL)
        with self.assertRaises(AuthorizationError):
            self.service.get_profile(_PRINCIPAL)
        with self.assertRaises(AuthorizationError):
            self.service.update_profile(_PRINCIPAL, "Changed")
        profile = self.store[str(_USER_ID)]
        self.assertEqual(profile.id, _USER_ID)
        self.assertFalse(profile.active)
        self.assertEqual(profile.display_name, "Former employee")
        self.assertEqual(len(self.store), 1)
        # The provisioning statement still ran (conflict-checked), but no
        # physical insert happened and the inactive row is unchanged.
        self.assertEqual(self.insert_calls, [str(_USER_ID)])

    def test_invalid_identity_is_rejected(self):
        for identity in (_USER_ID, str(_USER_ID), None, AuthenticatedPrincipal(UUID(int=0)),
                         AuthenticatedPrincipal("invalid")):
            with self.subTest(kind=type(identity).__name__):
                with self.assertRaises(ValidationError) as raised:
                    self.service.provision_profile(identity)
                self.assertEqual(raised.exception.error_code, "profile.invalid_identity")
                with self.assertRaises(ValidationError):
                    self.service.get_profile(identity)
                with self.assertRaises(ValidationError):
                    self.service.update_profile(identity, "Ada")
        self.assertEqual(len(self.store), 0)
        self.assertEqual(self.insert_calls, [])


class ProfileServiceTests(unittest.TestCase):
    def setUp(self):
        self.store: dict[str, Profile] = {}
        self.lock = threading.Lock()
        self.insert_calls: list = []
        self.service = _make_service(self.store, self.lock, self.insert_calls)

    def test_get_profile_returns_none_when_missing(self):
        self.assertIsNone(self.service.get_profile(_PRINCIPAL))

    def test_get_profile_returns_existing(self):
        self.store[str(_USER_ID)] = Profile(id=_USER_ID, active=True, display_name="Ada")

        profile = self.service.get_profile(_PRINCIPAL)

        self.assertEqual(profile.display_name, "Ada")
        self.assertTrue(profile.active)

    def test_update_only_changes_display_name(self):
        self.store[str(_USER_ID)] = Profile(id=_USER_ID, active=True, display_name="Ada")

        profile = self.service.update_profile(_PRINCIPAL, "  Ada Lovelace  ")

        self.assertEqual(profile.display_name, "Ada Lovelace")
        self.assertEqual(profile.id, _USER_ID)
        self.assertTrue(profile.active)
        self.assertEqual(len(self.store), 1)

    def test_update_rejects_empty_display_name(self):
        with self.assertRaises(ValidationError):
            self.service.update_profile(_PRINCIPAL, "")
        self.assertNotIn(str(_USER_ID), self.store)

    def test_update_rejects_control_characters(self):
        for bad in ("a\nb", "a\rb", "a\tb", "a\x7fb", "a\x1fb", "\tAda", "Ada\n", "a\x85b"):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(ValidationError):
                    self.service.update_profile(_PRINCIPAL, bad)

    def test_update_missing_profile_returns_none(self):
        self.assertIsNone(self.service.update_profile(_PRINCIPAL, "Ada"))


class ValidateDisplayNameTests(unittest.TestCase):
    def test_rejects_invisible_multiline_and_invalid_names(self):
        for bad in ("A\u202eB", "A\u200b", "\u200b", "A\u2028B", "A\u2029B",
                    "\ud800", "\u0300", " " * 100 + "X", None, 12):
            with self.subTest(value=repr(bad)), self.assertRaises(ValidationError):
                validate_display_name(bad)

    def test_valid_names_are_stripped(self):
        self.assertEqual(validate_display_name("  Ada  "), "Ada")
        self.assertEqual(validate_display_name("Jos\u00e9"), "Jos\u00e9")

    def test_empty_and_whitespace_names_rejected(self):
        for bad in ("", "   ", "\t\n"):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(ValidationError):
                    validate_display_name(bad)

    def test_length_limits(self):
        self.assertEqual(validate_display_name("x" * 100), "x" * 100)
        with self.assertRaises(ValidationError):
            validate_display_name("x" * 101)

    def test_control_characters_rejected(self):
        for bad in ("a\nb", "a\rb", "a\tb", "a\x7fb", "a\x1fb", "\tAda", "Ada\n", "a\x85b"):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(ValidationError):
                    validate_display_name(bad)


class ProfileResponseTests(unittest.TestCase):
    def test_response_exposes_only_profile_fields(self):
        created = datetime(2026, 12, 30, 12, 0, 0, tzinfo=timezone.utc)
        profile = Profile(
            id=_USER_ID, display_name="Ada", active=True, created_at=created
        )
        from app.api.schemas import ProfileResponse

        response = ProfileResponse.model_validate(profile)

        self.assertEqual(response.id, _USER_ID)
        self.assertEqual(response.display_name, "Ada")
        self.assertTrue(response.active)
        self.assertEqual(response.created_at, created)
        self.assertEqual(
            set(ProfileResponse.model_fields), {"id", "display_name", "active", "created_at"}
        )


class ProfileApiTests(unittest.TestCase):
    USER_ID = uuid4()

    @classmethod
    def setUpClass(cls):
        cls.app = FastAPI()
        register_exception_handlers(cls.app)
        cls.app.include_router(router)

    def setUp(self):
        self.principal = AuthenticatedPrincipal(user_id=self.USER_ID)
        self.app.dependency_overrides[get_authenticated_principal] = lambda: self.principal
        self.service_mock = Mock()
        self.patch = patch("app.services.profiles._service", self.service_mock)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.client = TestClient(self.app)

    def tearDown(self):
        self.app.dependency_overrides.clear()

    def test_provision_endpoint_returns_created_profile(self):
        self.service_mock.provision_profile.return_value = Profile(
            id=self.USER_ID, active=True, display_name=None, created_at=_CREATED_AT
        )

        response = self.client.post("/api/profiles/me")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["id"], str(self.USER_ID))
        self.assertIsNone(body["display_name"])
        self.assertTrue(body["active"])
        self.service_mock.provision_profile.assert_called_once_with(self.principal)

    def test_signed_subject_is_the_only_provisioned_identity(self):
        # Use the real dependency, signature and claims verifier, and service.
        # Only key retrieval and PostgreSQL are replaced by local fixtures.
        app = FastAPI()
        register_exception_handlers(app)
        app.include_router(router)
        settings = AuthSettings(_env_file=None, supabase_project_url="https://project.invalid")
        key = ec.generate_private_key(ec.SECP256R1())
        app.state.supabase_auth = Mock(
            settings=settings, signing_key=AsyncMock(return_value=key.public_key())
        )
        now = int(time.time())
        claims = {
            "iss": settings.supabase_jwt_issuer, "aud": "authenticated",
            "sub": str(self.USER_ID), "iat": now - 1, "exp": now + 120,
            "session_id": str(uuid4()), "role": "authenticated", "aal": "aal1",
            "is_anonymous": False, "email": "private@example.invalid",
            "user_metadata": {"sub": str(uuid4()), "role": "org_admin", "display_name": "Other"},
        }
        store, inserts = {}, []
        service = _make_service(store, threading.Lock(), inserts)
        with TestClient(app) as client, patch("app.services.profiles._service", service):
            def provision(subject, signer=key):
                token = jwt.encode(claims | {"sub": subject}, signer, algorithm="ES256",
                                   headers={"kid": "local"})
                return client.post("/api/profiles/me", headers={"Authorization": f"Bearer {token}"})

            for invalid in ("bad", str(UUID(int=0))):
                self.assertEqual(provision(invalid).status_code, 401)
            forged = provision(claims["sub"], ec.generate_private_key(ec.SECP256R1()))
            self.assertEqual(forged.status_code, 401)
            self.assertEqual(inserts, [])
            response = provision(claims["sub"])
            self.assertEqual(response.status_code, 200)
            self.assertEqual(inserts, [claims["sub"]])
            self.assertEqual(response.json()["id"], claims["sub"])
            self.assertIsNone(response.json()["display_name"])
            self.assertEqual(set(response.json()), {"id", "active", "display_name", "created_at"})

    def test_inactive_profile_denied_on_all_endpoints(self):
        store = {str(self.USER_ID): Profile(id=self.USER_ID, active=False, display_name="Former")}
        with patch("app.services.profiles._service", _make_service(store, threading.Lock(), [])):
            for method in ("post", "get", "patch"):
                with self.subTest(method=method):
                    kwargs = {"json": {"display_name": "Changed"}} if method == "patch" else {}
                    response = self.client.request(method, "/api/profiles/me", **kwargs)
                    self.assertEqual(response.status_code, 403)
                    self.assertEqual(response.json(), {"detail": "Profile inactive."})
        self.assertEqual(store[str(self.USER_ID)].display_name, "Former")

    def test_get_endpoint_returns_own_profile(self):
        self.service_mock.get_profile.return_value = Profile(
            id=self.USER_ID, display_name="Ada", active=True, created_at=_CREATED_AT
        )

        response = self.client.get("/api/profiles/me")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["display_name"], "Ada")
        self.service_mock.get_profile.assert_called_once_with(self.principal)

    def test_get_endpoint_returns_404_when_missing(self):
        self.service_mock.get_profile.return_value = None

        response = self.client.get("/api/profiles/me")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"detail": "Profile not found"})

    def test_update_endpoint_changes_only_display_name(self):
        self.service_mock.update_profile.return_value = Profile(
            id=self.USER_ID,
            display_name="Ada Lovelace",
            active=True,
            created_at=_CREATED_AT,
        )

        response = self.client.patch("/api/profiles/me", json={"display_name": "  Ada Lovelace  "})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["display_name"], "Ada Lovelace")
        self.service_mock.update_profile.assert_called_once_with(self.principal, "  Ada Lovelace  ")

    def test_patch_authenticates_before_parsing_json(self):
        self.app.dependency_overrides.clear()
        response = self.client.patch("/api/profiles/me", content=b"{",
                                     headers={"Content-Type": "application/json"})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.headers["www-authenticate"], "Bearer")
        self.service_mock.update_profile.assert_not_called()

    def test_patch_limits_streamed_body_even_with_valid_name(self):
        chunks = iter([b'{"display_name":"Ada"}', b" " * 4096])
        response = self.client.patch("/api/profiles/me", content=chunks,
                                     headers={"Content-Type": "application/json"})
        self.assertEqual(response.status_code, 413)
        self.service_mock.update_profile.assert_not_called()

    def test_patch_rejects_malformed_or_non_json_without_echo(self):
        for media_type, expected in (("application/json", 422), ("text/plain", 415)):
            with self.subTest(media_type=media_type):
                response = self.client.patch("/api/profiles/me", content=b'{"private-input":',
                                             headers={"Content-Type": media_type})
                self.assertEqual(response.status_code, expected)
                self.assertNotIn("private-input", response.text)
        self.service_mock.update_profile.assert_not_called()

    def test_update_rejects_protected_fields_in_body(self):
        response = self.client.patch(
            "/api/profiles/me",
            json={"display_name": "Ada", "active": False, "id": str(uuid4())},
        )

        self.assertEqual(response.status_code, 422)
        self.service_mock.update_profile.assert_not_called()

    def test_rejects_identity_input_instead_of_silently_provisioning(self):
        for method in ("POST", "GET", "PATCH"):
            for kwargs in ({"params": {"user_id": str(uuid4())}}, {"json": {"id": str(uuid4())}}):
                with self.subTest(method=method, source=list(kwargs)):
                    if method == "PATCH":
                        kwargs.setdefault("json", {})["display_name"] = "Ada"
                    response = self.client.request(method, "/api/profiles/me", **kwargs)
                    self.assertEqual(response.status_code, 422)
        self.assertEqual(self.service_mock.mock_calls, [])

    def test_validation_does_not_echo_untrusted_values(self):
        for field in ("id", "active", "created_at", "role", "organization_id", "password",
                      "access_token", "refresh_token", "user_metadata", "display_name"):
            with self.subTest(field=field):
                body = {"display_name": "Ada", field: "private-input" * 10}
                response = self.client.patch("/api/profiles/me", json=body)
                self.assertEqual(response.status_code, 422)
                self.assertNotIn("private-input", response.text)
        self.service_mock.update_profile.assert_not_called()

    def test_every_profile_operation_requires_authentication(self):
        self.app.dependency_overrides.clear()
        for method in ("POST", "GET", "PATCH"):
            with self.subTest(method=method):
                kwargs = {"json": {"display_name": "Ada"}} if method == "PATCH" else {}
                response = self.client.request(method, "/api/profiles/me", **kwargs)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.headers["www-authenticate"], "Bearer")
        self.assertEqual(self.service_mock.mock_calls, [])

    def test_update_rejects_invalid_display_name(self):
        self.service_mock.update_profile.side_effect = ValidationError(
            "Display name must not contain control characters.",
            error_code="profile.invalid_display_name",
            status_code=400,
        )

        response = self.client.patch("/api/profiles/me", json={"display_name": "a\nb"})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"detail": "Display name must not contain control characters."})

    def test_update_returns_404_when_profile_missing(self):
        self.service_mock.update_profile.return_value = None

        response = self.client.patch("/api/profiles/me", json={"display_name": "Ada"})

        self.assertEqual(response.status_code, 404)

    def test_provision_fails_closed_without_authentication(self):
        self.app.dependency_overrides.pop(get_authenticated_principal, None)
        with patch(
            "app.api.deps.get_auth_settings",
            return_value=AuthSettings(_env_file=None),
        ):
            response = self.client.post(
                "/api/profiles/me", headers={"Authorization": "Bearer token"}
            )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"detail": "Authentication unavailable"})


if __name__ == "__main__":
    unittest.main()
