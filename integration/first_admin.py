"""Synthetic first-admin rehearsal only. Never connect to hosted Auth or a hosted DB."""
from uuid import uuid4
import unittest

import psycopg

from .local import ADMIN, connect, require


def prepare(db):
    """The lab administrator creates a transaction-only operator for this test."""
    require(db.execute("SELECT version_num FROM documind.alembic_version").fetchall()
            == [("0002",)], "Expected 0002")
    db.execute("""
        CREATE ROLE dm_lab_operator NOLOGIN;
        GRANT USAGE ON SCHEMA documind TO dm_lab_operator;
        GRANT SELECT (id, active), INSERT (id), UPDATE (active)
            ON documind.profiles TO dm_lab_operator;
        GRANT SELECT (id, slug, name, active), INSERT (id, slug, name)
            ON documind.organizations TO dm_lab_operator;
        GRANT SELECT (id, profile_id, organization_id, active, role),
            INSERT (id, profile_id, organization_id, role)
            ON documind.memberships TO dm_lab_operator;
        GRANT SELECT (organization_id, actor_id, event, outcome),
            INSERT (organization_id, actor_id, event, outcome)
            ON documind.audit_logs TO dm_lab_operator;
        CREATE POLICY lab_read ON documind.organizations FOR SELECT TO dm_lab_operator USING (true);
        CREATE POLICY lab_read ON documind.memberships FOR SELECT TO dm_lab_operator USING (true);
        CREATE POLICY lab_read ON documind.audit_logs FOR SELECT TO dm_lab_operator
            USING (event = 'organization.bootstrapped');
    """)


def authorize(db, profile, tenant):
    # Simulate an operator binding independently approved IDs, never HTTP inputs.
    from psycopg import sql
    require(profile.int and tenant.int, "Invalid approval")
    db.execute(sql.SQL("""
        CREATE POLICY lab_profile ON documind.profiles FOR SELECT TO dm_lab_operator
            USING (id = {p});
        CREATE POLICY lab_lock ON documind.profiles FOR UPDATE TO dm_lab_operator
            USING (id = {p}) WITH CHECK (false);
        CREATE POLICY lab_insert ON documind.profiles FOR INSERT TO dm_lab_operator
            WITH CHECK (id = {p} AND active);
        CREATE POLICY lab_insert ON documind.organizations FOR INSERT TO dm_lab_operator
            WITH CHECK (id = {o} AND active);
        CREATE POLICY lab_insert ON documind.memberships FOR INSERT TO dm_lab_operator
            WITH CHECK (profile_id = {p} AND organization_id = {o} AND active AND role = 'org_admin');
        CREATE POLICY lab_insert ON documind.audit_logs FOR INSERT TO dm_lab_operator
            WITH CHECK (organization_id = {o} AND event = 'organization.bootstrapped'
                        AND outcome = 'success' AND actor_id IS NULL);
        SET LOCAL ROLE dm_lab_operator;
    """).format(p=sql.Literal(profile), o=sql.Literal(tenant)))


def bootstrap(db, profile, tenant, slug, name):
    require(db.execute("SELECT current_user, current_setting('transaction_isolation')").fetchone()
            == ("dm_lab_operator", "read committed"), "Wrong operator context")
    db.execute("SELECT pg_catalog.pg_advisory_xact_lock(4810048)")
    state = db.execute("SELECT active FROM documind.profiles WHERE id=%s FOR SHARE",
                       (profile,)).fetchone()
    require(state != (False,), "Inactive profile")

    def verify():
        require(db.execute("SELECT id, slug, name, active FROM documind.organizations").fetchall()
                == [(tenant, slug, name, True)], "Organization conflict")
        require(db.execute("SELECT active FROM documind.profiles WHERE id=%s", (profile,)).fetchall()
                == [(True,)], "Missing active profile")
        rows = db.execute("SELECT id, organization_id, profile_id, role, active FROM documind.memberships").fetchall()
        require(len(rows) == 1 and rows[0][1:] == (tenant, profile, "org_admin", True),
                "Membership conflict")
        require(db.execute("SELECT organization_id, actor_id, outcome FROM documind.audit_logs "
                           "WHERE event='organization.bootstrapped'").fetchall()
                == [(tenant, None, "success")], "Audit conflict")
        return rows[0][0]

    if db.execute("SELECT 1 FROM documind.organizations LIMIT 1").fetchone():
        return verify()
    if state is None:
        db.execute("INSERT INTO documind.profiles(id) VALUES (%s)", (profile,))
    db.execute("INSERT INTO documind.organizations(id,slug,name) VALUES (%s,%s,%s)",
               (tenant, slug, name))
    db.execute("INSERT INTO documind.memberships(id,organization_id,profile_id,role) "
               "VALUES (%s,%s,%s,'org_admin')", (uuid4(), tenant, profile))
    db.execute("INSERT INTO documind.audit_logs(organization_id,actor_id,event,outcome) "
               "VALUES (%s,NULL,'organization.bootstrapped','success')", (tenant,))
    return verify()


class FirstAdmin(unittest.TestCase):
    def test_restricted_bootstrap(self):
        with connect(ADMIN) as db, db.transaction(force_rollback=True):
            self.exercise(db)

    def exercise(self, db):
        prepare(db)
        profile, tenant = uuid4(), uuid4()
        args = profile, tenant, "lab", "Lab"
        with db.transaction(force_rollback=True):
            db.execute("INSERT INTO documind.profiles(id,active) VALUES (%s,false)", (profile,))
            authorize(db, profile, tenant)
            with self.assertRaisesRegex(RuntimeError, "Inactive"):
                bootstrap(db, *args)
        with db.transaction(force_rollback=True):
            db.execute("REVOKE INSERT (organization_id,actor_id,event,outcome) "
                       "ON documind.audit_logs FROM dm_lab_operator")
            authorize(db, profile, tenant)
            with self.assertRaises(psycopg.errors.InsufficientPrivilege), db.transaction():
                bootstrap(db, *args)
            for table in ("profiles", "organizations", "memberships"):
                self.assertIsNone(db.execute(f"SELECT id FROM documind.{table} LIMIT 1").fetchone())
        authorize(db, profile, tenant)
        member = bootstrap(db, *args)
        self.assertEqual(bootstrap(db, *args), member)
        for other in ((uuid4(), tenant, "lab", "Lab"), (profile, uuid4(), "lab", "Lab"),
                      (profile, tenant, "different", "Lab")):
            with self.assertRaises(RuntimeError):
                bootstrap(db, *other)
        db.execute("RESET ROLE")
        db.execute("SET LOCAL ROLE documind_runtime")
        db.execute("SELECT set_config('app.current_profile_id',%s,true), "
                   "set_config('app.current_organization_id',%s,true)", (str(profile), str(tenant)))
        self.assertEqual(db.execute("SELECT id,role FROM documind.memberships").fetchall(),
                         [(member, "org_admin")])
