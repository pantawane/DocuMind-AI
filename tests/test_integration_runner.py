"""Exercise acceptance exit codes without opening database connections."""
from contextlib import redirect_stderr
from io import StringIO
import unittest

from integration.runner import execute


class RunnerTests(unittest.TestCase):
    def test_partial_discovery_is_rejected_before_execution(self):
        suite = unittest.TestSuite([unittest.FunctionTestCase(lambda: None)])
        with redirect_stderr(StringIO()):
            self.assertEqual(execute(suite, minimum=2), 1)
            self.assertEqual(execute(suite, minimum=1), 0)

    def test_expected_failure_cannot_pass_acceptance(self):
        class Required(unittest.TestCase):
            @unittest.expectedFailure
            def test_required(self):
                self.fail("synthetic failure")

        with redirect_stderr(StringIO()):
            self.assertEqual(execute(unittest.TestSuite([Required("test_required")])), 1)
