"""Read-only owner preflight for a candidate 0002 deployment."""
from app.core.config import get_settings
from app.db.security import security_digest
from scripts.check_database import prompt_engine


def main() -> int:
    try:
        expected = get_settings().db_security_digest
        if not expected:
            raise ValueError()
        engine, _ = prompt_engine()
        try:
            with engine.connect() as conn:
                sql = conn.exec_driver_sql
                if sql("SELECT current_user").scalar_one() != "documind_migrator":
                    raise ValueError()
                if sql("SELECT version_num FROM documind.alembic_version").scalar_one() != "0002":
                    raise ValueError()
                if security_digest(sql) != expected:
                    raise ValueError()
        finally:
            engine.dispose()
    except Exception:
        print("FAIL  Verify TLS, migration owner, revision and reviewed security digest.")
        return 1
    print("PASS  Revision 0002 and security digest")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
