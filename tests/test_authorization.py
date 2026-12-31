"""Offline tenant decisions with synthetic rows. PostgreSQL locks are tested in integration."""

import time
import unittest
from dataclasses import FrozenInstanceError
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.authorization import (
    get_active_profile, require_document, require_owned_conversation, require_permission,
)
from app.api.deps import get_authenticated_principal, require_current_session
from app.api.exceptions import register_exception_handlers
from app.api.memberships import router
from app.auth.permissions import (
    DocumentAction, Permission, Role, check_permission, permits_document,
)
from app.auth.supabase import invalid_credentials
from app.auth.tokens import AuthenticatedPrincipal
from app.core.config import AuthSettings
from app.core.exceptions import AuthorizationError
from app.db.models import Conversation, Document, DocumentPermission, Membership, Organization, Profile
from app.services import authorization
from app.services.memberships import add_member, change_member


class AuthorizationTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", poolclass=StaticPool,
                               connect_args={"check_same_thread": False})
        self.addCleanup(engine.dispose)
        self.settings = []

        @event.listens_for(engine, "connect")
        def prepare(connection, _):
            connection.execute("ATTACH DATABASE ':memory:' AS documind")
            connection.create_function("set_config", 3, lambda *args: self.settings.append(args))

        for model in (Profile, Organization, Membership, Document, DocumentPermission, Conversation):
            model.__table__.create(engine)
        self.scope = sessionmaker(engine).begin
        from app.auth.tokens import CurrentSession
        from time import monotonic
        self.principal = CurrentSession(uuid4(), 4102444800, monotonic())
        self.a, self.b, self.ma, self.mb, self.other = [uuid4() for _ in range(5)]
        self.doc, self.foreign, self.conversation = uuid4(), uuid4(), uuid4()
        with self.scope() as session:
            session.add_all([
                Profile(id=self.principal.user_id), Profile(id=self.other),
                Organization(id=self.a, slug="a", name="A"),
                Organization(id=self.b, slug="b", name="B"),
                Membership(id=self.ma, organization_id=self.a, profile_id=self.principal.user_id,
                           role="employee"),
                Membership(id=self.mb, organization_id=self.b, profile_id=self.principal.user_id,
                           role="org_admin"),
                Membership(id=self.other, organization_id=self.b, profile_id=self.other,
                           role="employee"),
                Document(id=self.doc, organization_id=self.a, filename="a", uploaded_by=self.ma),
                Document(id=self.foreign, organization_id=self.b, filename="b", uploaded_by=self.other),
                Conversation(id=self.conversation, organization_id=self.b, owner_id=self.other),
            ])
        scope = patch("app.services.authorization.session_scope", self.scope)
        scope.start()
        self.addCleanup(scope.stop)
        self.app = FastAPI()
        register_exception_handlers(self.app)
        self.app.include_router(router)
        self.app.dependency_overrides[get_authenticated_principal] = lambda: self.principal

        @self.app.get("/audit", dependencies=[Depends(require_permission(Permission.READ_AUDIT))])
        @self.app.get("/profile", dependencies=[Depends(get_active_profile)])
        @self.app.get("/documents/{document_id}",
                      dependencies=[Depends(require_document(DocumentAction.READ))])
        @self.app.get("/conversations/{conversation_id}",
                      dependencies=[Depends(require_owned_conversation)])
        def allowed():
            return {"ok": True}

        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    def get(self, path, org):
        return self.client.get(path, headers={"X-Organization-ID": str(org), "X-Role": "org_admin"})

    def test_immutable_identity_and_distinct_context(self):
        context = authorization.current_membership(self.principal, self.a)
        self.assertEqual(context.membership_id, self.ma)
        self.assertEqual(self.settings, [
            ("app.current_profile_id", str(self.principal.user_id), 1),
            ("app.current_organization_id", str(self.a), 1),
        ])
        with self.assertRaises(FrozenInstanceError):
            context.role = Role.ORG_ADMIN
        with self.assertRaises(FrozenInstanceError):
            self.principal.user_id = uuid4()
        with self.assertRaises(AuthorizationError):
            check_permission(context, "arbitrary")
        self.assertFalse(permits_document(Role.ORG_ADMIN, "arbitrary", "write"))

    def test_dual_member_and_untrusted_selector(self):
        self.assertEqual(self.get("/memberships/me", self.a).json()["role"], "employee")
        self.assertEqual(self.get("/audit", self.a).status_code, 403)
        self.assertEqual(self.get("/audit", self.b).status_code, 200)
        self.assertEqual(self.get("/audit", uuid4()).status_code, 403)
        name = "X-Organization-ID"
        for headers in ([], [(name, "invalid")], [(name, "0" * 36)],
                        [(name, str(self.a)), (name, str(self.b))]):
            with self.subTest(headers=headers):
                self.assertEqual(self.client.get("/audit", headers=headers).status_code, 400)

    def test_signed_metadata_and_forged_headers_cannot_grant_admin(self):
        self.app.dependency_overrides.clear()
        settings = AuthSettings(_env_file=None, supabase_project_url="https://project.invalid")
        key = ec.generate_private_key(ec.SECP256R1())
        provider = Mock(settings=settings, signing_key=AsyncMock(return_value=key.public_key()),
                        check_session=AsyncMock())
        self.app.state.supabase_auth = provider
        now = int(time.time())
        token = jwt.encode({
            "iss": settings.supabase_jwt_issuer, "aud": "authenticated",
            "sub": str(self.principal.user_id), "iat": now - 1, "exp": now + 120,
            "session_id": str(uuid4()), "role": "authenticated", "aal": "aal1",
            "is_anonymous": False, "user_metadata": {"role": "org_admin", "organization_id": str(self.b)},
        }, key, algorithm="ES256", headers={"kid": "local"})
        headers = {"Authorization": "Bearer " + token, "X-Organization-ID": str(self.a),
                   "X-Role": "org_admin", "X-Profile-ID": str(self.other)}
        result = self.client.get("/memberships/me", headers=headers)
        self.assertEqual(result.json()["role"], "employee")
        self.assertIn("no-store", result.headers["cache-control"])
        self.assertEqual(self.client.get("/audit", headers=headers).status_code, 403)
        provider.check_session.side_effect = invalid_credentials()
        with patch("app.api.memberships.change_member") as change:
            result = self.client.patch("/memberships/" + str(self.ma), headers=headers,
                                       json={"role": "org_admin"})
            self.assertEqual(result.status_code, 401)
            self.assertEqual(provider.check_session.await_count, 1)
            change.assert_not_called()

    def test_membership_api_contract(self):
        paths = self.app.openapi()["paths"]
        operation = paths["/memberships/{membership_id}"]["patch"]
        self.assertEqual({p["name"] for p in operation["parameters"] if p["required"]},
                         {"membership_id", "X-Organization-ID"})
        schema = operation["requestBody"]["content"]["application/json"]["schema"]
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["properties"]["role"]["enum"], [r.value for r in Role])

    def test_active_chain_rechecked_and_removal_effective(self):
        for model, key in ((Organization, self.b), (Profile, self.principal.user_id),
                           (Membership, self.mb)):
            with self.subTest(model=model):
                with self.scope() as session:
                    session.get(model, key).active = False
                self.assertEqual(self.get("/audit", self.b).status_code, 403)
                with self.scope() as session:
                    session.get(model, key).active = True
                self.assertEqual(self.get("/audit", self.b).status_code, 200)
        with self.scope() as session:
            session.delete(session.get(Membership, self.mb))
        self.assertEqual(self.get("/audit", self.b).status_code, 403)

    def test_hidden_documents_and_revocation(self):
        path = "/documents/" + str(self.doc)
        missing = self.get("/documents/" + str(uuid4()), self.a)
        self.assertEqual(missing.status_code, 404)
        for org in (self.a, self.b):
            denied = self.get(path, org)
            self.assertEqual((denied.status_code, denied.json()), (404, missing.json()))
        grant_id = uuid4()
        with self.scope() as session:
            session.add(DocumentPermission(id=grant_id, organization_id=self.a,
                                           document_id=self.doc, member_id=self.ma, permission="read"))
        self.assertEqual(self.get(path, self.a).status_code, 200)
        with self.assertRaises(AuthorizationError):
            authorization.authorize_document(self.principal, self.a, self.doc, DocumentAction.SUBMIT_VERSION)
        with self.scope() as session:
            session.get(DocumentPermission, grant_id).permission = "write"
        authorization.authorize_document(self.principal, self.a, self.doc, DocumentAction.SUBMIT_VERSION)
        with self.scope() as session:
            session.delete(session.get(DocumentPermission, grant_id))
        self.assertEqual(self.get(path, self.a).status_code, 404)
        self.assertEqual(self.get("/documents/" + str(self.foreign), self.b).status_code, 200)
        with self.scope() as session:
            session.get(Document, self.foreign).active = False
        self.assertEqual(self.get("/documents/" + str(self.foreign), self.b).status_code, 404)

    def test_kb_admin_and_grant_boundaries(self):
        with self.scope() as session:
            session.get(Membership, self.mb).role = "kb_admin"
        self.assertEqual(self.get("/audit", self.b).status_code, 403)
        context = authorization.current_membership(self.principal, self.b)
        with self.assertRaises(AuthorizationError):
            check_permission(context, Permission.MANAGE_MEMBERS)
        for permission in (Permission.CREATE_DOCUMENT, Permission.VIEW_JOBS):
            check_permission(context, permission)
        for action in DocumentAction:
            self.assertTrue(permits_document(context.role, action, None))
        for action in (DocumentAction.MANAGE_GRANTS, DocumentAction.RETIRE):
            self.assertFalse(permits_document(Role.EMPLOYEE, action, "write"))

    def test_private_conversations_including_admin(self):
        path = "/conversations/" + str(self.conversation)
        self.assertEqual(self.get(path, self.b).status_code, 404)
        with self.scope() as session:
            session.get(Conversation, self.conversation).owner_id = self.mb
        self.assertEqual(self.get(path, self.b).status_code, 200)
        self.assertEqual(self.get(path, self.a).status_code, 404)
        with self.scope() as session:
            session.get(Conversation, self.conversation).active = False
        self.assertEqual(self.get(path, self.b).status_code, 404)

    def test_profile_dependency_requires_existing_active_profile(self):
        with patch("app.services.profiles.get_profile", return_value=None) as lookup:
            self.assertEqual(self.client.get("/profile").status_code, 403)
            lookup.assert_called_once_with(self.principal)

    def test_sensitive_routes_cannot_fall_back_to_local_verification(self):
        path = "/memberships/" + str(self.ma)
        for method in ("post", "patch", "delete"):
            result = self.client.request(method, "/memberships" if method == "post" else path,
                                         content=b"{")
            self.assertEqual(result.status_code, 401)
            self.assertEqual(result.headers["www-authenticate"], "Bearer")
        self.app.dependency_overrides.clear()
        self.assertEqual(self.client.get("/memberships/me").status_code, 401)
        self.assertEqual(self.settings, [])

    def test_command_payloads_reject_identity_and_ownership_fields(self):
        self.app.dependency_overrides[require_current_session] = lambda: self.principal
        path = "/memberships/" + str(self.ma)
        headers = {"X-Organization-ID": str(self.b)}
        with patch("app.api.memberships.change_member") as change:
            for field in ("organization_id", "profile_id", "actor_id", "active", "id"):
                result = self.client.patch(path, headers=headers, json={"role": "org_admin", field: "private"})
                self.assertEqual(result.status_code, 422)
                self.assertNotIn("private", result.text)
            for invalid in (None, "superuser", True):
                self.assertEqual(self.client.patch(path, headers=headers,
                                                   json={"role": invalid}).status_code, 422)
            change.assert_not_called()
            self.assertEqual(self.client.patch(path, headers=headers, json={"role": "employee"}).status_code, 204)
            change.assert_called_once_with(self.principal, self.b, self.ma, role=Role.EMPLOYEE)
        with patch("app.api.memberships.add_member") as create:
            result = self.client.post("/memberships", headers=headers, json={
                "profile_id": str(uuid4()), "organization_id": str(self.a), "role": "org_admin",
            })
            self.assertEqual(result.status_code, 422)
            create.assert_not_called()

    def test_ambiguous_or_malformed_commands_never_reach_services(self):
        self.app.dependency_overrides[require_current_session] = lambda: self.principal
        headers = [("X-Organization-ID", str(self.b)), ("Content-Type", "application/json")]
        path = "/memberships/" + str(self.other)
        with patch("app.api.memberships.change_member") as change:
            for body in (br'{"role":"employee","r\u006fle":"org_admin"}',
                         b"[" * 1500 + b"]" * 1500, b"\xff", b"{"):
                self.assertEqual(self.client.patch(path, headers=headers, content=body).status_code, 422)
            response = self.client.patch(path, headers=headers + [("Content-Type", "text/plain")],
                                         content=b'{"role":"employee"}')
            self.assertEqual(response.status_code, 415)
            change.assert_not_called()
        with patch("app.api.memberships.add_member") as create:
            body = f'{{"profile_id":"{self.other}","profile_id":"{uuid4()}","role":"employee"}}'
            self.assertEqual(self.client.post("/memberships", headers=headers, content=body).status_code, 422)
            create.assert_not_called()
            create.return_value = uuid4()
            result = self.client.post("/memberships", headers=headers,
                                      json={"profile_id": str(self.other), "role": "employee"})
            self.assertEqual(result.status_code, 201)
            create.assert_called_once_with(self.principal, self.b, self.other, Role.EMPLOYEE)

    def test_invalid_roles_never_reach_persistence(self):
        with self.assertRaises(AuthorizationError):
            add_member(self.principal, self.a, uuid4(), "org_admin")
        with self.assertRaises(AuthorizationError):
            change_member(self.principal, self.a, self.ma, role="org_admin")
        self.assertEqual(self.settings, [])
