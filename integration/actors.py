"""Committed synthetic graphs for independent runtime connections at 0002."""

from dataclasses import dataclass
from uuid import UUID, uuid4

import psycopg

from .fixtures import Tenant, insert, remove_tenants
from .local import connect
from .profiles import LabCase


@dataclass(frozen=True)
class Actor:
    profile: UUID
    member: UUID


class AccessCase(LabCase):
    def setUp(self) -> None:
        self.newcomer = uuid4()  # A signed subject without a profile yet.
        with connect() as db, db.transaction():
            self.a, self.b = Tenant(db), Tenant(db)
            self.profiles = [self.a.profile, self.b.profile, self.newcomer]
            self.rows_a, self.rows_b = self.a.populate(), self.b.populate()
            for tenant in (self.a, self.b):
                db.execute("UPDATE document_versions SET active=true WHERE id=%s", (tenant.version,))
            self.admin_a = self.member(self.a, "org_admin")
            self.admin_b = self.member(self.b, "org_admin")
            self.kb = self.member(self.a, "kb_admin")
            self.inactive_member = self.member(self.a, "employee", active=False)
            self.inactive_profile = self.member(self.a, "employee")
            db.execute("UPDATE profiles SET active=false WHERE id=%s", (self.inactive_profile.profile,))
            self.dual_a = self.member(self.a, "kb_admin")
            self.dual_b = self.member(self.b, "employee", profile=self.dual_a.profile)
            self.outsider = self.profile(db)
        self.addCleanup(remove_tenants, [self.a.org, self.b.org], self.profiles)

    def profile(self, db: psycopg.Connection) -> UUID:
        subject = insert(db, "profiles", id=uuid4())
        self.profiles.append(subject)
        return subject

    def member(self, tenant: Tenant, role: str, *, active: bool = True,
               profile: UUID | None = None) -> Actor:
        subject = profile or self.profile(tenant.conn)
        return Actor(subject, tenant.add("memberships", profile_id=subject, role=role, active=active))
