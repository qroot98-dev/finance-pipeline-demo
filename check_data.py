"""
check_data.py

Read-only sanity checks on the database. Changes nothing.

  1. Large income rows (>= $500), month by month -- to confirm each one is
     really income and not money moving between your own accounts.
  2. Possible duplicates between a CSV row and a SimpleFIN row: same account,
     same amount, dates within 3 days. Should be rare or none.

Run:  python check_data.py
"""

import sqlite3

DB_PATH = "family_finance.db"
MIN_INCOME = 500


def label(institution, account_type, mask):
    return f"{institution.split()[0]} {account_type}" + (f" {mask}" if mask else "")


def main():
    conn = sqlite3.connect(DB_PATH)
    has_mask = any(r[1] == "account_mask" for r in conn.execute("PRAGMA table_info(Accounts)"))
    mask = "a.account_mask" if has_mask else "NULL"

    print(f"=== Income rows of ${MIN_INCOME}+ ===")
    rows = conn.execute(f"""
        SELECT substr(t.txn_date, 1, 7), t.txn_date, a.institution, a.account_type, {mask},
               t.amount, t.description
        FROM Transactions t JOIN Accounts a ON t.account_id = a.account_id
        WHERE t.txn_type = 'income' AND t.amount >= ?
        ORDER BY 1, t.amount DESC
    """, (MIN_INCOME,)).fetchall()
    current = None
    for month, d, inst, typ, m, amount, desc in rows:
        if month != current:
            current = month
            total = sum(r[5] for r in rows if r[0] == month)
            print(f"\n{month}  (these rows total ${total:,.2f})")
        print(f"  {d}  {amount:>10,.2f}  {label(inst, typ, m):<26} {desc[:48]}")

    print("\n=== Possible duplicates (CSV row vs SimpleFIN row) ===")
    dups = conn.execute("""
        SELECT a.txn_date, b.txn_date, a.amount, a.description, b.description
        FROM Transactions a JOIN Transactions b
          ON a.account_id = b.account_id AND a.amount = b.amount
         AND ABS(julianday(a.txn_date) - julianday(b.txn_date)) <= 3
        WHERE (a.source_transaction_id IS NULL OR a.source_transaction_id NOT LIKE 'sf:%')
          AND b.source_transaction_id LIKE 'sf:%'
        ORDER BY a.txn_date
    """).fetchall()
    if not dups:
        print("None found.")
    for d1, d2, amount, desc1, desc2 in dups[:30]:
        print(f"  {d1} / {d2}  {amount:>9,.2f}  {desc1[:30]}  |  {desc2[:30]}")
    if len(dups) > 30:
        print(f"  ... and {len(dups) - 30} more")
    conn.close()


if __name__ == "__main__":
    main()