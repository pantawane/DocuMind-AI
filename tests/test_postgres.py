"""Offline coverage only. All driver calls are intercepted."""

import io
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, call, patch

from pydantic import ValidationError
from sqlalchemy import event, text
from sqlalchemy.pool import NullPool

from app.core.config import Settings
from app.core.exceptions import ConfigurationError
from app.db import postgres as pg
from scripts import check_database as probe

PASSWORD = "x:@/ ?#%+\\"
DSN = "postgresql://tester:x%3A%40%2F%20%3F%23%25%2B%5C@unit.invalid:5432/example"


class PostgresTests(unittest.TestCase):
    def setUp(self):
        self.settings = Settings(_env_file=None, database_url=DSN, db_ssl_root_cert=__file__)
        config = patch.object(pg, "get_settings", return_value=self.settings)
        config.start()
        self.addCleanup(config.stop)
        driver = patch.object(pg.psycopg, "connect", side_effect=RuntimeError(DSN))
        self.connect = driver.start()
        self.addCleanup(driver.stop)
        self.addCleanup(pg.dispose_engine)

    def test_lazy_pool_and_disposal(self):
        engine = pg.get_engine()
        self.assertIs(engine, pg.get_engine())
        self.assertEqual(engine.pool.size(), 3)
        self.assertTrue(engine.hide_parameters)
        self.assertFalse(engine.echo)
        pg.dispose_engine()
        self.assertIsNot(engine, pg.get_engine())
        self.connect.assert_not_called()

    def test_runtime_transaction_uses_configured_timeout(self):
        self.settings.db_statement_timeout_ms = 1234
        connection = MagicMock()
        connection.exec_driver_sql.return_value.scalar_one.return_value = True
        pg.get_engine().dispatch.begin(connection)
        reset, timeout = connection.exec_driver_sql.call_args_list
        self.assertEqual(timeout, call("SET LOCAL statement_timeout = 1234"))
        for name in ("current_profile_id", "current_organization_id", "profile_only"):
            self.assertIn(f"pg_catalog.set_config('app.{name}', '', true)", reset.args[0])

    def test_unexpected_runtime_login_fails_before_application_queries(self):
        connection = MagicMock()
        connection.exec_driver_sql.return_value.scalar_one.return_value = False
        with self.assertRaises(pg.DatabaseError):
            pg.get_engine().dispatch.begin(connection)

    def test_missing_configuration(self):
        self.settings.database_url = None
        with self.assertRaises(ConfigurationError):
            pg.get_engine()
        self.connect.assert_not_called()

    def test_missing_ca_is_rejected_before_connect(self):
        self.settings.db_ssl_root_cert = ""
        self.assertRaises(ConfigurationError, pg.get_engine)
        self.connect.assert_not_called()

    def test_invalid_settings(self):
        for key in ("db_pool_size", "db_max_overflow", "db_pool_timeout",
                    "db_pool_recycle", "db_connect_timeout", "db_statement_timeout_ms"):
            with self.subTest(key=key), self.assertRaises(ValidationError):
                Settings(_env_file=None, **{key: -1 if key == "db_max_overflow" else 0})
        Settings(_env_file=None, db_max_overflow=0)

    def test_url_redaction_and_invalid_configuration(self):
        for value in (repr(self.settings), self.settings.model_dump_json(), repr(pg.get_engine())):
            self.assertNotIn("unit.invalid", value)
            self.assertNotIn("tester", value)
        for invalid in ("broken" + DSN, DSN + "?sslmode=disable"):
            pg.dispose_engine()
            with patch.object(pg, "get_settings", return_value=Settings(
                _env_file=None, database_url=invalid, db_ssl_root_cert=__file__
            )), self.assertRaises(ConfigurationError) as caught:
                pg.get_engine()
            self.assertNotIn(DSN, str(caught.exception))

    def test_connection_failure_and_tls(self):
        with self.assertRaises(pg.DatabaseError) as caught:
            with pg.session_scope() as session:
                session.execute(text("SELECT 1"))
        self.assertNotIn(DSN, repr(caught.exception))
        options = self.connect.call_args.kwargs
        self.assertEqual(options["sslmode"], "verify-full")
        self.assertEqual(options["sslrootcert"], str(Path(__file__).resolve()))
        self.assertEqual(options["connect_timeout"], 5)
        self.assertEqual(options["password"], PASSWORD)

    def test_rollback_and_close_preserve_caller_exception(self):
        session = pg._session_factory(bind=pg.get_engine())
        events = []
        event.listen(session, "after_rollback", lambda _: events.append("rollback"))
        with patch.object(pg, "_session_factory", return_value=session), patch.object(
            session, "close", wraps=session.close
        ) as close:
            with self.assertRaisesRegex(ValueError, "caller"):
                with pg.session_scope():
                    raise ValueError("caller")
            close.assert_called_once()
        self.assertEqual(events, ["rollback"])

    def test_dependency_commits_and_closes(self):
        dependency = pg.get_db_session()
        session = next(dependency)
        events = []
        event.listen(session, "after_commit", lambda _: events.append("commit"))
        with patch.object(session, "close", wraps=session.close) as close:
            self.assertRaises(StopIteration, next, dependency)
            close.assert_called_once()
        self.assertEqual(events, ["commit"])


class ProbeTests(unittest.TestCase):
    def test_prompt_round_trip_without_settings_sources(self):
        answers = ["unit.invalid", "", "", "tester", __file__]
        with patch("builtins.input", side_effect=answers), patch.object(
            probe, "getpass", return_value=PASSWORD
        ), patch.object(Settings, "__init__", side_effect=AssertionError):
            engine, database = probe.prompt_engine()
        self.assertEqual(database, "postgres")
        self.addCleanup(engine.dispose)
        self.assertIsInstance(engine.pool, NullPool)
        connection = MagicMock()
        engine.dispatch.begin(connection)
        self.assertEqual(connection.exec_driver_sql.call_args_list, [
            call("SET TRANSACTION READ ONLY"),
            call("SET LOCAL statement_timeout = 5000"),
        ])
        with patch.object(pg.psycopg, "connect", side_effect=RuntimeError(DSN)) as connect:
            self.assertRaises(pg.DatabaseError, engine.connect)
        options = connect.call_args.kwargs
        self.assertEqual(options["password"], PASSWORD)
        self.assertEqual(options["port"], 5432)
        self.assertEqual(options["dbname"], "postgres")

    def run_probe(self, extension=("0.8.2", "extensions"), distance=0.0, mode="on"):
        engine = MagicMock()
        connection = engine.connect.return_value.__enter__.return_value
        result = connection.exec_driver_sql.return_value
        result.scalar_one.side_effect = [mode, 1, "160003", "example", "tester", distance]
        result.one_or_none.return_value = extension
        connection.dialect.identifier_preparer.quote_identifier.return_value = '"extensions"'
        output = io.StringIO()
        with patch.object(probe, "prompt_engine", return_value=(engine, "example")), redirect_stdout(output):
            code = probe.main()
        connection.rollback.assert_called_once()
        engine.dispose.assert_called_once()
        connection.commit.assert_not_called()
        self.assertNotIn("tester", output.getvalue())
        self.assertNotIn(DSN, output.getvalue())
        return code, output.getvalue(), connection

    def test_missing_extension(self):
        code, output, _ = self.run_probe(extension=None)
        self.assertEqual(code, 1)
        self.assertIn("FAIL  pgvector installed", output)

    def test_verification_failures(self):
        for options in ({"mode": "off"}, {"distance": 1}, {"distance": RuntimeError(DSN)},
                        {"extension": ("0.8.2", 'bad"schema')}):
            code, output, _ = self.run_probe(**options)
            self.assertEqual(code, 1)
            self.assertIn("FAIL", output)

    def test_success(self):
        code, output, connection = self.run_probe()
        self.assertEqual(code, 0)
        self.assertIn("PASS  Cosine distance", output)
        self.assertIn('OPERATOR("extensions".<=>)', connection.exec_driver_sql.call_args.args[0])

    def test_connection_error_is_private(self):
        engine = MagicMock()
        engine.connect.side_effect = RuntimeError(DSN)
        output = io.StringIO()
        with patch.object(probe, "prompt_engine", return_value=(engine, "example")), redirect_stdout(output):
            self.assertEqual(probe.main(), 1)
        self.assertNotIn(DSN, output.getvalue())
        engine.dispose.assert_called_once()
