"""
simplefin_preview.py

Read-only look at what SimpleFIN has for each linked account: how many
transactions, how far back they go, and (for your Maplebrook accounts) how that
lines up with the last transaction already in your database from CSV files.

Nothing is written anywhere. The output has no descriptions or amounts --
just counts and dates -- so it's safe to paste back into the chat.

Run:  python simplefin_preview.py            (last 90 days, 1 request)
      python simplefin_preview.py --deep     (probe back 2 years, 8 requests)

SimpleFIN allows 90 days per request and about 24 requests per day, so
--deep is for occasional use, not every run.
(Uses the connection saved by simplefin_connect.py.)
"""

import sqlite3
import sys
import time
import urllib.error
from datetime import datetime, timezone

from simplefin_connect import ACCESS_FILE, api_get, explain_http_error

DB_PATH = "family_finance.db"
DAYS_BACK = 90  # ask for an explicit date range; without one the window may be very short


def clean_name(name):
    name = name or ""
    return name.removesuffix(" Jordan")


def last_csv_dates():
    """Latest transaction date already in the database, per Maplebrook account type."""
    try:
        conn = sqlite3.connect(DB_PATH)
        rows = conn.execute("""
            SELECT a.account_type, MAX(t.txn_date), COUNT(t.transaction_id)
            FROM Accounts a
            LEFT JOIN Transactions t ON t.account_id = a.account_id
            WHERE a.institution = 'Maplebrook Credit Union'
            GROUP BY a.account_type
        """).fetchall()
        conn.close()
        return {r[0]: (r[1], r[2]) for r in rows}
    except sqlite3.Error:
        return {}


def main():
    if not ACCESS_FILE.exists():
        print("No saved connection. Run simplefin_connect.py first.")
        return
    access_url = ACCESS_FILE.read_text().strip()

    windows = 8 if "--deep" in sys.argv else 1
    now = int(time.time())
    accounts = {}  # account id -> {"info": acct, "txns": {txn id: txn}}
    for i in range(windows):
        params = {"pending": 1, "start-date": now - (i + 1) * DAYS_BACK * 86400}
        if i > 0:
            params["end-date"] = now - i * DAYS_BACK * 86400
        try:
            data = api_get(access_url, "/accounts", params)
        except urllib.error.HTTPError as e:
            explain_http_error(f"asking SimpleFIN for transactions (window {i + 1})", e)
            break
        for message in data.get("errors", []):
            print(f"SimpleFIN notice: {message}")
        for acct in data.get("accounts", []):
            entry = accounts.setdefault(acct.get("id"), {"info": acct, "txns": {}})
            for t in acct.get("transactions", []):
                entry["txns"][t.get("id")] = t
        if windows > 1:
            time.sleep(1)

    csv_dates = last_csv_dates()
    maplebrook_type = {"Free Checking": "Checking", "Savings": "Savings", "Visa": "Credit Card"}

    for entry in accounts.values():
        acct = entry["info"]
        txns = list(entry["txns"].values())
        dates, pending = [], 0
        for t in txns:
            posted = t.get("posted") or 0
            if t.get("pending") or posted == 0:
                pending += 1
                continue
            dates.append(datetime.fromtimestamp(posted, tz=timezone.utc).date())

        name = acct.get("name", "")
        print(f"{clean_name(acct.get('org', {}).get('name'))} | {name}")
        if dates:
            print(f"   {len(txns)} transactions, {min(dates)} to {max(dates)}, {pending} pending")
        else:
            print(f"   {len(txns)} transactions, {pending} pending")

        if "Maplebrook" in (acct.get("org", {}).get("name") or ""):
            for key, acct_type in maplebrook_type.items():
                if name.startswith(key) and acct_type in csv_dates:
                    last, count = csv_dates[acct_type]
                    print(f"   Database already holds {count} {acct_type} rows, latest {last}")
        print()


if __name__ == "__main__":
    main()
