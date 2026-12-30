"""
show_uncategorized.py

Read-only. Lists the transactions that ended up "Uncategorized", grouped by
merchant, biggest groups first -- so we can add patterns to
categorize_transactions.py. Changes nothing.

Run:  python show_uncategorized.py
"""

import re
import sqlite3

DB_PATH = "family_finance.db"


def normalize(description):
    """Group 'QUIKFUEL 123' and 'QUIKFUEL 456' together."""
    return re.sub(r"\s+", " ", re.sub(r"[\d#*~]+", " ", description.upper())).strip()[:45]


def main():
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute("""
        SELECT t.description, t.amount, a.institution, a.account_type
        FROM Transactions t
        JOIN Categories c ON t.category_id = c.category_id
        JOIN Accounts a ON t.account_id = a.account_id
        WHERE c.category_name = 'Uncategorized'
    """).fetchall()
    conn.close()

    groups = {}
    for description, amount, institution, account_type in rows:
        key = normalize(description)
        g = groups.setdefault(key, {"count": 0, "total": 0.0, "sources": set()})
        g["count"] += 1
        g["total"] += amount
        g["sources"].add(institution.split()[0])

    print(f"{len(rows)} uncategorized transactions in {len(groups)} groups\n")
    print(f"{'count':>5}  {'total':>10}  {'from':<10} merchant text")
    for key, g in sorted(groups.items(), key=lambda kv: (-kv[1]["count"], kv[1]["total"])):
        print(f"{g['count']:>5}  {g['total']:>10,.2f}  {','.join(sorted(g['sources']))[:10]:<10} {key}")


if __name__ == "__main__":
    main()
