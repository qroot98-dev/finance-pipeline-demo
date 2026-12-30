"""
import_transactions.py

Scans the current folder for CSV files, matches each one to the right
account using the "Account Name" line at the top of the file, and loads
its transactions into the database.

Handles this bank's export quirks:
  - First 3 lines are metadata (Account Name / Account Number / Date Range),
    not real columns.
  - Debit and credit are two separate columns instead of one signed amount.
  - The real merchant text lives in "Memo", not "Description" --
    "Description" is just a coarse transaction type.
  - Some rows (like pending-credit comments) have no amount at all -- skipped.
  - Some transaction types are money moving between your OWN accounts
    (transfers, credit card / loan payments) -- tagged as "transfer",
    not income or expense.

Duplicate protection: each row's "Transaction Number" from the bank is
stored as source_transaction_id, which has a UNIQUE index in the database.
Re-running this on the same file (or an overlapping export window) now
skips transactions already imported instead of double-counting them.
"""

import csv
import glob
import sqlite3
from datetime import datetime

DB_PATH = "family_finance.db"

TRANSFER_LABELS = {
    "online transfer",
    "transfer",
    "online payment",
    "online loan advance",
}


def get_account_lookup(conn):
    # Only Maplebrook accounts: these CSVs are Maplebrook exports, and other institutions
    # can have accounts of the same type (e.g. Cloudmere Savings, Samplecard Credit Card).
    cur = conn.cursor()
    cur.execute("""
        SELECT account_id, account_type FROM Accounts
        JOIN Family_Members ON Accounts.member_id = Family_Members.member_id
        WHERE Family_Members.first_name = 'Jordan'
          AND Accounts.institution = 'Maplebrook Credit Union'
    """)
    return {account_type.lower(): account_id for account_id, account_type in cur.fetchall()}


def get_transfer_category_id(conn):
    cur = conn.cursor()
    cur.execute("SELECT category_id FROM Categories WHERE category_name = 'Transfer'")
    row = cur.fetchone()
    return row[0] if row else None


def match_account_id(header_name, lookup):
    name = header_name.lower()
    if "checking" in name:
        return lookup.get("checking")
    if "saving" in name:
        return lookup.get("savings")
    if "visa" in name or "credit" in name:
        return lookup.get("credit card")
    return None


def parse_amount(value):
    value = value.strip().replace(",", "")
    return float(value) if value else None


def import_csv(conn, path, lookup, transfer_category_id):
    cur = conn.cursor()
    inserted, skipped = 0, 0
    income, expense, transfer_net = 0.0, 0.0, 0.0

    with open(path, newline="") as f:
        first_line = f.readline()
        account_name = first_line.split(":", 1)[1].strip()
        account_id = match_account_id(account_name, lookup)
        if account_id is None:
            print(f"  Skipping {path} -- couldn't match account '{account_name}'")
            return 0, 0, 0.0, 0.0, 0.0

        f.readline()  # Account Number -- not needed
        f.readline()  # Date Range -- not needed

        reader = csv.DictReader(f)
        for row in reader:
            debit = parse_amount(row.get("Amount Debit", ""))
            credit = parse_amount(row.get("Amount Credit", ""))
            if debit is None and credit is None:
                continue  # comment/annotation row, no real transaction

            amount = debit if debit is not None else credit
            txn_date = datetime.strptime(row["Date"], "%m/%d/%Y").date().isoformat()
            type_label = row["Description"].strip()
            description = f'{type_label}: {row["Memo"].strip()}'
            source_id = row.get("Transaction Number", "").strip() or None

            if type_label.lower() in TRANSFER_LABELS:
                txn_type = "transfer"
                category_id = transfer_category_id
            else:
                category_id = None
                txn_type = "income" if amount > 0 else "expense"

            cur.execute(
                """INSERT OR IGNORE INTO Transactions
                   (account_id, category_id, txn_date, description, amount, txn_type, source_transaction_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (account_id, category_id, txn_date, description, amount, txn_type, source_id)
            )

            if cur.rowcount == 0:
                skipped += 1
                continue

            inserted += 1
            if txn_type == "transfer":
                transfer_net += amount
            elif amount > 0:
                income += amount
            else:
                expense += amount

    return inserted, skipped, income, expense, transfer_net


def main():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON;")
    lookup = get_account_lookup(conn)
    transfer_category_id = get_transfer_category_id(conn)

    total_inserted, total_skipped = 0, 0
    total_income, total_expense, total_transfer = 0.0, 0.0, 0.0

    for path in sorted(glob.glob("*.csv")):
        inserted, skipped, income, expense, transfer_net = import_csv(
            conn, path, lookup, transfer_category_id
        )
        if inserted or skipped:
            print(f"{path}: {inserted} new | {skipped} already imported, skipped")
        total_inserted += inserted
        total_skipped += skipped
        total_income += income
        total_expense += expense
        total_transfer += transfer_net

    conn.commit()
    conn.close()

    print("---")
    print(f"New rows imported:      {total_inserted}")
    print(f"Already-imported rows skipped: {total_skipped}")
    print(f"Real income (new):      ${total_income:,.2f}")
    print(f"Real expense (new):     ${total_expense:,.2f}")
    print(f"Internal transfers (new): ${total_transfer:,.2f}")


if __name__ == "__main__":
    main()
