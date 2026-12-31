# Phase 4.8 first administrator rehearsal

Run `python -m integration rehearse` and then `python -m integration test`
on a fresh disposable lab. The rehearsal rejects inherited helper access,
admin rights and missing SET rights at revision 0001. The first-admin test
requires revision 0002 and an empty lab.

The [test](../../integration/first_admin.py) uses synthetic approved UUIDs.
The lab administrator creates a temporary NOLOGIN role and policies within
a rollback-only transaction. The operator can lock the approved profile
and insert the approved identity, organization, membership and audit event.
An advisory lock serializes cooperating initializers. Run during an exclusive
maintenance window since unrelated writers do not take that lock.

An exact retry verifies one active organization, the approved active profile,
one matching active administrator and one successful bootstrap audit record.
Missing audit permission must roll back all inserts. The test switches to
the runtime role to check visibility before rolling back all data and DDL.
The audit actor is null because the offline operator has no membership.
PostgreSQL generates the request UUID.

This is a lab exercise only. It does not verify a live Supabase user, authorize
a hosted change, or create a persistent bootstrap function or HTTP endpoint.
For hosted work, independently verify the confirmed non-anonymous account,
organization ID, slug, name and approval record. Keep the approval outside
tenant data. A separate review of the restricted operator session and a
post-commit check through a fresh runtime login are still required.
Do not send tenant traffic to the pilot chat or ingestion routes.
