"""Internal entry point for the isolated interpreter."""
import os
import sys
import unittest


def baseline_tests():
    from . import acceptance, authorization, profiles
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(acceptance.Security)
    suite.addTest(profiles.BaselineProfiles("test_runtime_fails_closed_before_policy_migration"))
    suite.addTest(authorization.BaselineAuthorization("test_runtime_denied_under_0001"))
    return execute(suite, minimum=5)


def local_only(event: str, args: tuple) -> None:
    """Block external Python socket traffic, including accidental provider requests."""
    if event == "socket.getaddrinfo":
        host = args[0]
    elif event == "socket.connect" and isinstance(args[1], tuple):
        host = args[1][0]
    else:
        return
    if host not in ("127.0.0.1", "::1", "localhost"):
        raise RuntimeError("External network disabled in the test runner")


def check_empty_lab() -> None:
    from .local import connect, require, versions
    from .rehearsal import TABLES, catalog

    with connect() as db:
        versions(db)
        catalog(db, "0002")
        for name in TABLES:
            require(db.execute(f"SELECT 1 FROM documind.{name} LIMIT 1").fetchone() is None,
                    "Expected empty disposable table: " + name)


def integration_suite(full: bool) -> unittest.TestSuite:
    from . import acceptance, authorization, first_admin, identity, matrix, profiles, security

    suite = unittest.TestSuite()
    if full:
        for case in (acceptance.Schema, acceptance.Tenancy, acceptance.Documents,
                     acceptance.Jobs, acceptance.Retrieval, acceptance.Conversations):
            suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(case))
    for case in (profiles.Profiles, authorization.TenantAuthorization):
        suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(case))
    for module in (security, first_admin, matrix, identity):
        suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(module))
    return suite


def run(action: str):
    if action in ("offline", "test", "security", "rehearse"):
        sys.addaudithook(local_only)
        from app.core.config import AuthSettings, Settings
        # Routes construct settings at import time. Disable both sources first.
        Settings.model_config["env_file"] = None
        AuthSettings.model_config["env_file"] = None
    if action == "offline":
        return execute(unittest.defaultTestLoader.discover("tests"), minimum=233)
    if action in ("test", "security"):
        check_empty_lab()
        full = action == "test"
        result = execute(integration_suite(full=full), minimum=60 if full else 39)
        check_empty_lab()
        return result
    if action in ("start", "clean", "psql"):
        from . import cluster
        return getattr(cluster, action)()
    from . import rehearsal
    return getattr(rehearsal, action)()


def execute(suite, *, minimum=1):
    discovered = suite.countTestCases()
    if discovered < minimum:
        print(f"Discovered {discovered} tests, expected at least {minimum}", file=sys.stderr)
        return 1
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if result.skipped or result.expectedFailures or result.testsRun != discovered:
        print("Acceptance requires every discovered test to run and pass", file=sys.stderr)
        return 1
    return int(not result.wasSuccessful())


if __name__ == "__main__":
    if os.environ.get("COMPOSE_DISABLE_ENV_FILE") != "1" or any(
        k.startswith("PG") or k.endswith("DATABASE_URL") for k in os.environ
    ):
        sys.exit("Run python -m integration instead")
    sys.exit(run(sys.argv[1]))
