"""
test_pipeline.py

Checks duplicate imports, transfers and monthly totals. Uses only fictional
data and a temporary folder; it never touches family_finance.db here.

Run:  python -m unittest -v
"""

import contextlib
import csv
import io
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import categorize_transactions
import import_holdings
import import_simplefin
import import_transactions
import push_to_sheets
import run_demo
import setup_database
from make_sample_data import SAMPLE_DIR

MEMBER = "Jordan"


class PipelineTest(unittest.TestCase):
    """Each test starts in an empty temporary folder with a fresh database."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)
        self.run_script(setup_database)

    def run_script(self, module, *args):
        with mock.patch.object(sys, "argv", [module.__name__, *args]), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            module.main()
        return out.getvalue()

    def use_sample(self, *names):
        for name in names:
            shutil.copy(SAMPLE_DIR / name, name)

    def import_simplefin(self):
        self.run_script(import_simplefin, "--sample", str(SAMPLE_DIR / "simplefin.json"), "--apply")

    @contextlib.contextmanager
    def db(self):
        conn = sqlite3.connect("family_finance.db")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def query(self, sql, params=()):
        with self.db() as conn:
            return conn.execute(sql, params).fetchall()

    def count(self, table="Transactions"):
        return self.query(f"SELECT COUNT(*) FROM {table}")[0][0]

    def account(self, institution, account_type):
        """Id of an account, created if it doesn't exist yet."""
        with self.db() as conn:
            row = conn.execute("SELECT account_id FROM Accounts WHERE institution = ? AND account_type = ?",
                               (institution, account_type)).fetchone()
            if row:
                return row[0]
            return conn.execute("INSERT INTO Accounts (member_id, institution, account_type) VALUES (1, ?, ?)",
                                (institution, account_type)).lastrowid

    def add(self, account_id, day, amount, txn_type, description="TEST"):
        with self.db() as conn:
            return conn.execute(
                "INSERT INTO Transactions (account_id, txn_date, description, amount, txn_type) "
                "VALUES (?, ?, ?, ?, ?)", (account_id, day, description, amount, txn_type)).lastrowid

    def matches(self):
        with self.db() as conn:
            return push_to_sheets.get_transfer_matches(conn, MEMBER)

    def summary(self):
        with self.db() as conn:
            return push_to_sheets.get_monthly_summary(conn, MEMBER)


class DuplicateImports(PipelineTest):
    def test_same_csv_twice_adds_nothing(self):
        self.use_sample("checking.csv")
        self.run_script(import_transactions)
        first = self.count()
        self.assertEqual(first, 19)
        self.run_script(import_transactions)
        self.assertEqual(self.count(), first)

    def test_overlapping_csv_exports_count_once(self):
        self.use_sample("checking.csv", "checking_overlap.csv")
        output = self.run_script(import_transactions)
        self.assertEqual(self.count(), 19)
        self.assertIn("checking_overlap.csv: 0 new | 5 already imported", output)

    def test_two_real_purchases_that_look_alike_are_both_kept(self):
        Path("checking.csv").write_text(
            "Account Name : Free Checking\nAccount Number : SAMPLE\nDate Range : x\n"
            "Transaction Number,Date,Description,Memo,Amount Debit,Amount Credit\n"
            "A1,07/01/2026,Purchase,BLUE FINCH CAFE,-4.00,\n"
            "A2,07/01/2026,Purchase,BLUE FINCH CAFE,-4.00,\n")
        self.run_script(import_transactions)
        self.assertEqual(self.count(), 2)

    def test_simplefin_twice_adds_nothing(self):
        self.import_simplefin()
        transactions, balances, accounts = self.count(), self.count("Balances"), self.count("Accounts")
        self.assertGreater(transactions, 0)
        self.import_simplefin()
        self.assertEqual((self.count(), self.count("Balances"), self.count("Accounts")),
                         (transactions, balances, accounts))

    def test_simplefin_skips_dates_the_csv_covers(self):
        self.use_sample("checking.csv")
        self.run_script(import_transactions)
        self.import_simplefin()
        rows = self.query("""SELECT MIN(txn_date), COUNT(*) FROM Transactions
                             WHERE source_transaction_id LIKE 'sf:demo-checking:%'""")
        self.assertEqual(rows, [("2026-09-01", 10)])

    def test_dry_run_saves_nothing(self):
        self.run_script(import_simplefin, "--sample", str(SAMPLE_DIR / "simplefin.json"))
        self.assertEqual(self.count(), 0)

    def test_same_statements_twice_add_nothing(self):
        shutil.copytree(SAMPLE_DIR / "Northwind Statements", "Northwind Statements")
        self.run_script(import_holdings)
        self.assertEqual(self.count("Holdings"), 9)
        self.run_script(import_holdings)
        self.assertEqual(self.count("Holdings"), 9)


class Transfers(PipelineTest):
    def setUp(self):
        super().setUp()
        self.checking = self.account("Maplebrook Credit Union", "Checking")
        self.savings = self.account("Maplebrook Credit Union", "Savings")

    def test_matching_legs_are_internal(self):
        a = self.add(self.checking, "2026-07-10", -300, "transfer")
        b = self.add(self.savings, "2026-07-11", 300, "transfer")
        self.assertEqual(self.matches(), {a, b})

    def test_match_window_is_five_days(self):
        a = self.add(self.checking, "2026-07-10", -300, "transfer")
        b = self.add(self.savings, "2026-07-15", 300, "transfer")
        self.add(self.checking, "2026-08-10", -200, "transfer")
        self.add(self.savings, "2026-08-16", 200, "transfer")
        self.assertEqual(self.matches(), {a, b})

    def test_legs_in_the_same_account_do_not_match(self):
        self.add(self.checking, "2026-07-10", -300, "transfer")
        self.add(self.checking, "2026-07-10", 300, "transfer")
        self.assertEqual(self.matches(), set())

    def test_each_leg_is_used_once(self):
        self.add(self.checking, "2026-07-10", -300, "transfer")
        self.add(self.checking, "2026-07-10", -300, "transfer")
        self.add(self.savings, "2026-07-11", 300, "transfer")
        self.assertEqual(len(self.matches()), 2)
        july = self.summary()["2026-07"]
        self.assertEqual((july["internal"], july["external"]), (300, -300))

    def test_move_to_own_untracked_account_is_a_transfer_not_spending(self):
        self.add(self.checking, "2026-07-12", -150, "expense", "JORDAN RIVERS OTHER BANK")
        self.run_script(categorize_transactions)
        july = self.summary()["2026-07"]
        self.assertEqual((july["expense"], july["external"]), (0, -150))

    def test_card_payment_is_a_transfer_only_once_the_card_is_tracked(self):
        card = self.account("Samplecard", "Credit Card")
        self.add(card, "2026-07-04", -80, "expense", "EVERYSHOP")
        before = self.add(self.checking, "2026-06-18", -80, "expense", "SAMPLECARD EPAYMENT")
        after = self.add(self.checking, "2026-07-18", -80, "expense", "SAMPLECARD EPAYMENT")
        self.run_script(categorize_transactions)
        types = dict(self.query("SELECT transaction_id, txn_type FROM Transactions"))
        self.assertEqual((types[before], types[after]), ("expense", "transfer"))

    def test_simplefin_row_types(self):
        cases = [
            ("Checking", -300, "Online Transfer TO SAVINGS", "transfer"),
            ("Checking", -5, "TRANSFER FEE", "expense"),
            ("Checking", -50, "GREENBASKET", "expense"),
            ("Checking", 2100, "EXAMPLECO PAYROLL", "income"),
            ("Checking", -700, "Transfer TO CASEY MORGAN", "expense"),
            ("Checking", 700, "Transfer FROM CASEY MORGAN", "expense"),
            ("Checking", -150, "JORDAN RIVERS OTHER BANK", "transfer"),
            ("Savings", 300, "FROM CHECKING", "transfer"),
            ("Savings", 4.10, "INTEREST PAID", "income"),
            ("Credit Card", 110, "PAYMENT RECEIVED - THANK YOU", "transfer"),
            ("Credit Card", 20, "EVERYSHOP REFUND", "expense"),
        ]
        for account_type, amount, description, expected in cases:
            with self.subTest(description=description):
                self.assertEqual(import_simplefin.classify(account_type, amount, description), expected)


class RoommateRent(PipelineTest):
    def setUp(self):
        super().setUp()
        self.checking = self.account("Maplebrook Credit Union", "Checking")

    def july(self):
        self.run_script(categorize_transactions)
        with self.db() as conn:
            _, rows = push_to_sheets.get_spending_matrix(conn, MEMBER)
        return self.summary()["2026-07"], {row[0]: row[1] for row in rows}

    def test_money_sent_to_roommate_is_rent(self):
        self.add(self.checking, "2026-07-01", -700, "expense", "PAYMENT TO CASEY MORGAN")
        totals, spending = self.july()
        self.assertEqual((totals["expense"], totals["external"]), (-700, 0))
        self.assertEqual(spending["Rent"], 700)

    def test_money_from_roommate_lowers_rent_and_is_not_income(self):
        self.add(self.checking, "2026-07-01", -1400, "expense", "RENTWELL PROPERTY MGMT")
        self.add(self.checking, "2026-07-02", 700, "income", "PAYMENT FROM CASEY MORGAN")
        totals, spending = self.july()
        self.assertEqual((totals["income"], totals["expense"], totals["external"]), (0, -700, 0))
        self.assertEqual(spending["Rent"], 700)

    def test_rows_saved_as_transfers_are_corrected(self):
        self.add(self.checking, "2026-07-01", -700, "transfer", "Online Transfer: JORDAN RIVERS TO CASEY MORGAN")
        totals, spending = self.july()
        self.assertEqual((totals["expense"], totals["external"]), (-700, 0))
        self.assertEqual(spending["Rent"], 700)


class MonthlyTotals(PipelineTest):
    def test_months_are_kept_apart(self):
        checking = self.account("Maplebrook Credit Union", "Checking")
        self.add(checking, "2026-07-31", 1000, "income")
        self.add(checking, "2026-07-31", -40, "expense")
        self.add(checking, "2026-08-01", -60, "expense")
        months = self.summary()
        self.assertEqual((months["2026-07"]["income"], months["2026-07"]["expense"]), (1000, -40))
        self.assertEqual((months["2026-08"]["income"], months["2026-08"]["expense"]), (0, -60))

    def test_investing_counts_as_savings_not_spending(self):
        checking = self.account("Maplebrook Credit Union", "Checking")
        self.add(checking, "2026-07-22", -250, "expense", "HARBORLIGHT BROKERAGE")
        self.run_script(categorize_transactions)
        july = self.summary()["2026-07"]
        self.assertEqual((july["savings"], july["expense"]), (250, 0))

    def test_portfolio_value_carries_forward(self):
        snapshots = [("2026-07-31", 1500.0), ("2026-09-30", 1580.0)]
        values = [push_to_sheets.portfolio_value_for_month(m, snapshots)
                  for m in ("2026-06", "2026-07", "2026-08", "2026-09")]
        self.assertEqual(values, [0.0, 1500.0, 1500.0, 1580.0])


class WholePipeline(unittest.TestCase):
    """Runs every script on the sample data, as run_demo.py does.

    The expected numbers were added up by hand from make_sample_data.py:
      Income    2 x 2,100 payroll + 4.10 + 6.25 interest
      Rent      1,400 split with Casey, so 700 a month whoever pays the landlord
      Expense   July: 700 rent + 86.40 groceries + 73.50 Visa + 112.94 Samplecard
                August: 92.15 groceries, plus a 5.00 fee, less a 20.00 refund
                September: 78.30 groceries, plus 9.00 uncategorized
      Internal  300 to savings + 110 Samplecard payment + 120 Visa payment
      External  250 arriving at Harborlight, less 150 to Jordan's other bank
                in July, plus 75 from it in September
    """

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        with mock.patch("subprocess.run", side_effect=cls.quiet(run_demo.subprocess.run)), \
                contextlib.redirect_stdout(io.StringIO()):
            report = run_demo.run(tmp.name)
        cls.tabs = {}
        for path in report.glob("*.csv"):
            with open(path, newline="", encoding="utf-8") as f:
                cls.tabs[path.stem] = list(csv.DictReader(f))

    @staticmethod
    def quiet(real_run):
        return lambda *args, **kwargs: real_run(*args, capture_output=True, **kwargs)

    def test_monthly_totals(self):
        columns = ["Month", "Income", "Expense", "Net", "Savings", "Internal Transfers",
                   "External Net", "Portfolio Value"]
        actual = [[r["Month"]] + [float(r[c]) for c in columns[1:]] for r in self.tabs["Aggregate"]]
        self.assertEqual(actual, [
            ["2026-07", 4210.35, -972.84, 3237.51, 250, 530, 100, 1500],
            ["2026-08", 4210.35, -963.59, 3246.76, 250, 530, 250, 1540],
            ["2026-09", 4210.35, -973.74, 3236.61, 250, 530, 325, 1580],
        ])

    def test_spending_tab_agrees_with_monthly_totals(self):
        total = self.tabs[f"{MEMBER} Spending"][-1]
        self.assertEqual(total["Category"], "Total")
        for row in self.tabs["Aggregate"]:
            self.assertEqual(float(total[row["Month"]]), -float(row["Expense"]))

    def test_every_tab_is_written(self):
        self.assertEqual(set(self.tabs), {"Aggregate", "Data Freshness", MEMBER, f"{MEMBER} Investments",
                                          f"{MEMBER} Balances", f"{MEMBER} Spending"})


if __name__ == "__main__":
    unittest.main()
