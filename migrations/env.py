"""PostgreSQL-only Alembic entry point. Offline rendering needs no settings."""

from alembic import command, context
from alembic.util import CommandError

from app.db import models  # noqa: F401 -- register every mapper before reflection
from app.db.base import Base
from migrations.pg_types import Vector
from migrations.runtime import STATEMENT_TIMEOUT_MS, migration_engine

target_metadata = Base.metadata


def include_name(name, type_, parent_names):
    if type_ == "schema":
        return name == "documind"
    if type_ == "table":
        return (parent_names["schema_name"] == "documind"
                and f"documind.{name}" in target_metadata.tables)
    return True


def include_object(obj, name, type_, reflected, compare_to):
    table = obj if type_ == "table" else getattr(obj, "table", None)
    return (table is not None and table.schema == "documind"
            and table.key in target_metadata.tables)


def render_item(type_, obj, autogen_context):
    from app.db.models.document_chunk import ExtensionVector

    if type_ == "type" and isinstance(obj, (ExtensionVector, Vector)):
        autogen_context.imports.add("from migrations.pg_types import Vector")
        return f"Vector({obj.dim!r})"
    return False


# The version table is created by run_migrations(), before revision 0001 runs.
# Guard CREATE even with IF NOT EXISTS so a pre-provisioned owner needs no
# database-wide CREATE privilege. Do not take over another role's schema.
def preflight_sql():
    # Inspection, autogeneration and rollback must not bootstrap a missing schema.
    opts = context.get_context().opts
    cli = getattr(context.config.cmd_opts, "cmd", None)
    upgrade = cli[0] is command.upgrade if cli else (
        opts.get("destination_rev") not in (None, "base") and not opts.get("starting_rev")
    )
    provision = "CREATE SCHEMA IF NOT EXISTS documind;" if upgrade else (
        "RAISE EXCEPTION 'Expected an existing documind schema';"
    )
    return f"""
DO $preflight$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_extension e
        JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace
        WHERE e.extname = 'vector' AND n.nspname = 'extensions'
    ) THEN
        RAISE EXCEPTION 'Expected vector in extensions';
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_catalog.pg_roles
        WHERE rolname = current_user AND (rolsuper OR rolbypassrls)
    ) OR current_user IN ('anon', 'authenticated', 'service_role') THEN
        RAISE EXCEPTION 'Use a dedicated migration owner';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = 'documind') THEN
        {provision}
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_namespace
        WHERE nspname = 'documind' AND nspowner = (
            SELECT oid FROM pg_catalog.pg_roles WHERE rolname = current_user
        )
    ) THEN
        RAISE EXCEPTION 'Unexpected documind owner';
    END IF;
END;
$preflight$
"""


def run(connection=None):
    offline = connection is None
    context.configure(
        connection=connection,
        dialect_name="postgresql",
        target_metadata=target_metadata,
        version_table_schema="documind",
        include_schemas=True,
        include_name=include_name,
        include_object=include_object,
        render_item=render_item,
        compare_type=True,
        literal_binds=offline,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        if offline:  # Online, build_engine applies this at transaction start.
            context.execute(f"SET LOCAL statement_timeout = {STATEMENT_TIMEOUT_MS}")
        context.execute("SET LOCAL lock_timeout = 5000")
        context.execute("SET LOCAL search_path = pg_catalog, pg_temp")
        context.execute(preflight_sql())
        context.run_migrations()


def run_online():
    engine = migration_engine()
    try:
        # Keep reflection of qualified vector types local to this engine.
        engine.dialect.ischema_names = {
            **engine.dialect.ischema_names, "extensions.vector": Vector,
        }
        with engine.connect() as connection:
            if connection.dialect.default_schema_name == "documind":
                raise CommandError("Remove documind from the login's default search path.")
            run(connection)
    except CommandError:
        raise
    except Exception:
        raise CommandError(
            "Migration failed. Check TLS, migration owner, vector in extensions, "
            "timeouts and revision state. See docs/database/08-migration-guide.md."
        ) from None
    finally:
        engine.dispose()


if context.is_offline_mode():
    run()
else:
    run_online()
