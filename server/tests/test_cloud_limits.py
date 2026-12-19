import tempfile
import unittest
from pathlib import Path

from cloud_limits import DailyBudget


class DailyBudgetTests(unittest.TestCase):
    def test_usage_remains_after_reopening_database(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "quota.sqlite3"
            budget = DailyBudget(database)
            try:
                self.assertTrue(budget.reserve("voice", 1, daily=1, monthly=3))
            finally:
                budget.db.close()

            budget = DailyBudget(database)
            try:
                self.assertFalse(budget.reserve("voice", 1, daily=1, monthly=3))
                self.assertTrue(budget.reserve("vocab", 1, daily=1, monthly=3))
            finally:
                budget.db.close()

    def test_denied_usage_does_not_consume_monthly_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            budget = DailyBudget(Path(directory) / "quota.sqlite3")
            try:
                self.assertTrue(budget.reserve("ota", 2, daily=10, monthly=3))
                self.assertFalse(budget.reserve("ota", 2, daily=10, monthly=3))
                self.assertTrue(budget.reserve("ota", 1, daily=10, monthly=3))
            finally:
                budget.db.close()
