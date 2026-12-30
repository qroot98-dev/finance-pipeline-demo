"""
import_simplefin.py

Pulls recent transactions and balances from SimpleFIN into the database.

SAFE BY DEFAULT: running it plainly is a DRY RUN. It reads the database and
SimpleFIN, shows what it WOULD add, and writes nothing. Add --apply to save.

    python import_simplefin.py                 dry run (look, don't touch)
    python import_simplefin.py --apply         really import
    python import_simplefin.py --days 180      first run only: reach further back
                                               (SimpleFIN depth varies by bank)
    python import_simplefin.py --sample FILE   read a local sample file instead
                                               of SimpleFIN (no login needed)

How it avoids double-counting:
  * Every SimpleFIN transaction is stored with an id starting "sf:", so
    re-running never adds the same transaction twice.
  * For accounts you already loaded from CSV files (Maplebrook), SimpleFIN rows
    are skipped inside the date range your CSVs already cover, and added
    outside it (older or newer). The CSV history stays as-is.
  * Pending transactions are skipped until they post.

How rows are typed (same idea as import_transactions.py):
  * Checking / credit cards: money moving between your own accounts
    (transfers, card payments) is "transfer"; everything else is income
    (money in) or expense (money out). A refund on a card is a negative
    expense, not income.
  * Savings / brokerage / crypto: everything is "transfer" except interest,
    dividends, payroll and tax refunds, which are income. Every transaction
    is still saved, so the detail is there -- it just doesn't inflate income
    or spending.
  * Fees are always expenses, even if the line says "transfer".
  * Lines containing "Future Amount" are advance notices of an ACH, not posted
    amounts; they're saved but kept neutral (transfer) so they can't double-count.

Balances for every linked account are saved once per day in a Balances table.
"""

import re
import sqlite3
import sys
import time
import urllib.error
from datetime import datetime, timezone

from simplefin_connect import ACCESS_FILE, api_get, explain_http_error, load_sample

DB_PATH = "family_finance.db"
MEMBER = "Jordan"
WINDOW_DAYS = 35          # SimpleFIN recommends requests of 45 days or less
MAX_HISTORY_DAYS = 90     # what banks reliably provide; --days can go further
OVERLAP_DAYS = 10         # re-fetch a little history each run; duplicates are ignored

# Which SimpleFIN accounts to track and how.
# (text in institution name, text in account name, institution label, account type, mode)
# mode: "transactions" = save transactions + balance, "balance" = balance only,
#       "skip" = ignore. First matching rule wins, so specific rules go first.
ACCOUNT_RULES = [
    ("Maplebrook", "Free Checking", "Maplebrook Credit Union", "Checking", "transactions"),
    ("Maplebrook", "Savings", "Maplebrook Credit Union", "Savings", "transactions"),
    ("Maplebrook", "Money Market", "Maplebrook Credit Union", "Money Market", "skip"),
    ("Maplebrook", "Visa", "Maplebrook Credit Union", "Credit Card", "transactions"),
    ("Cloudmere", "", "Cloudmere Bank", "Savings", "transactions"),
    ("Samplecard", "", "Samplecard", "Credit Card", "transactions"),
    ("Harborlight", "", "Harborlight Brokerage", "Brokerage", "transactions"),
    ("Pixelvest", "Crypto", "Pixelvest", "Crypto", "balance"),
    ("Pixelvest", "", "Pixelvest", "Brokerage", "balance"),
]

HOLDING_TYPES = {"Savings", "Brokerage", "Crypto", "Money Market"}

# Your own name, as it appears on moves to/from your accounts at other banks.
# Anything mentioning it is a transfer, never income or expense.
OWN_NAMES = ["JORDAN RIVERS"]
OWN_NAME_RE = re.compile("|".join(re.escape(n) for n in OWN_NAMES), re.IGNORECASE)

# A roommate who splits the rent. Money sent to them is rent; money they send
# you is their share, which lowers your rent cost and isn't income.
# Keep in step with RENT_SHARE_PATTERNS in categorize_transactions.py.
ROOMMATE_NAMES = ["CASEY MORGAN"]
ROOMMATE_RE = re.compile("|".join(re.escape(n) for n in ROOMMATE_NAMES), re.IGNORECASE)

TRANSFER_RE = re.compile(
    r"\btransfer\b|\bxfer\b|\btfr\b|online payment|loan advance|samplecard epayment|"
    r"samplecard.*(payment|epay)|autopay|automatic payment|payment.*thank you",
    re.IGNORECASE,
)
# Money coming INTO a savings/brokerage account that is really income, not a move.
INCOME_HINT_RE = re.compile(
    r"interest|dividend|\bint\b|payroll|\bexampleco\b|tax refund|\brfnd\b|direct dep",
    re.IGNORECASE,
)
FEE_RE = re.compile(r"\bfee\b", re.IGNORECASE)
ADVANCE_RE = re.compile(r"future amount", re.IGNORECASE)  # advance notice of an ACH, not a posted amount
CARD_PAYMENT_RE = re.compile(r"payment", re.IGNORECASE)


# ---------- small helpers ----------

def clean_org(name):
    name = name or ""
    return name.removesuffix(f" {MEMBER}")


def rule_for(org, name):
    for org_sub, name_sub, institution, acct_type, mode in ACCOUNT_RULES:
        if org_sub.lower() in org.lower() and name_sub.lower() in name.lower():
            return institution, acct_type, mode
    return None


def mask_of(name):
    m = re.search(r"\((\w+)\)\s*$", name or "")
    return m.group(1) if m else None


def to_date(epoch):
    return datetime.fromtimestamp(epoch, tz=timezone.utc).date().isoformat()


def classify(acct_type, amount, description):
    """Return 'income', 'expense' or 'transfer'."""
    if ADVANCE_RE.search(description):
        return "transfer"  # neutral until the real posted line shows up; still saved for review
    if FEE_RE.search(description):  # a fee is a real cost even if it says "transfer"
        if acct_type == "Credit Card":
            return "expense"
        return "expense" if amount < 0 else "income"
    if ROOMMATE_RE.search(description):
        return "expense"  # rent split: positive when it's their share coming in
    if OWN_NAME_RE.search(description):
        return "transfer"  # money moving between your own accounts
    if acct_type in HOLDING_TYPES:
        if amount > 0 and INCOME_HINT_RE.search(description):
            return "income"
        return "transfer"
    if TRANSFER_RE.search(description):
        return "transfer"
    if acct_type == "Credit Card":
        if amount > 0 and CARD_PAYMENT_RE.search(description):
            return "transfer"
        return "expense"  # purchases are negative; refunds are positive expenses
    return "income" if amount > 0 else "expense"


# ---------- database ----------

def has_column(conn, table, column):
    return any(r[1] == column for r in conn.execute(f"PRAGMA table_info({table})"))


def migrate(conn):
    if not has_column(conn, "Accounts", "simplefin_id"):
        conn.execute("ALTER TABLE Accounts ADD COLUMN simplefin_id TEXT")
    if not has_column(conn, "Accounts", "account_mask"):
        conn.execute("ALTER TABLE Accounts ADD COLUMN account_mask TEXT")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS Balances (
            balance_id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER REFERENCES Accounts(account_id),
            as_of_date DATE,
            balance DECIMAL(14,2),
            UNIQUE(account_id, as_of_date)
        )
    """)


def get_member_id(conn):
    row = conn.execute("SELECT member_id FROM Family_Members WHERE first_name = ?", (MEMBER,)).fetchone()
    return row[0] if row else None


def find_account(conn, member_id, sf_id, institution, acct_type, with_sf_col):
    if with_sf_col:
        row = conn.execute("SELECT account_id FROM Accounts WHERE simplefin_id = ?", (sf_id,)).fetchone()
        if row:
            return row[0], True
        sql = ("SELECT account_id FROM Accounts WHERE member_id = ? AND institution = ? "
               "AND account_type = ? AND simplefin_id IS NULL ORDER BY account_id LIMIT 1")
    else:
        sql = ("SELECT account_id FROM Accounts WHERE member_id = ? AND institution = ? "
               "AND account_type = ? ORDER BY account_id LIMIT 1")
    row = conn.execute(sql, (member_id, institution, acct_type)).fetchone()
    return (row[0], False) if row else (None, False)


def csv_window(conn, account_id):
    """First and last date already loaded from CSV files (anything not from SimpleFIN)."""
    if account_id is None:
        return None, None
    row = conn.execute(
        """SELECT MIN(txn_date), MAX(txn_date) FROM Transactions
           WHERE account_id = ? AND (source_transaction_id IS NULL
                                     OR source_transaction_id NOT LIKE 'sf:%')""",
        (account_id,),
    ).fetchone()
    return row[0], row[1]


# ---------- SimpleFIN ----------

def fetch_all(access_url, start_ts, end_ts, fetch=api_get):
    accounts = {}
    notices = set()
    requests_made = 0
    window = WINDOW_DAYS * 86400
    s = start_ts
    while s < end_ts:
        e = min(s + window, end_ts)
        data = fetch(access_url, "/accounts", {"pending": 1, "start-date": s, "end-date": e})
        requests_made += 1
        notices.update(data.get("errors", []))
        for acct in data.get("accounts", []):
            entry = accounts.setdefault(acct["id"], {"info": acct, "txns": {}})
            entry["info"] = acct
            for t in acct.get("transactions", []):
                entry["txns"][t["id"]] = t
        s = e
        if s < end_ts:
            time.sleep(1)
    return accounts, notices, requests_made


# ---------- main ----------

def main():
    apply = "--apply" in sys.argv
    days = MAX_HISTORY_DAYS
    if "--days" in sys.argv:
        days = int(sys.argv[sys.argv.index("--days") + 1])

    if "--sample" in sys.argv:
        fetch, now = load_sample(sys.argv[sys.argv.index("--sample") + 1])
        access_url = None
    elif ACCESS_FILE.exists():
        fetch, now = api_get, int(time.time())
        access_url = ACCESS_FILE.read_text().strip()
    else:
        print("No saved SimpleFIN connection. Run simplefin_connect.py first.")
        return

    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON;")
    if apply:
        migrate(conn)
    with_sf_col = has_column(conn, "Accounts", "simplefin_id")

    member_id = get_member_id(conn)
    if member_id is None:
        print(f"No family member '{MEMBER}' found -- run setup_database.py first.")
        return

    last_sf = conn.execute(
        "SELECT MAX(txn_date) FROM Transactions WHERE source_transaction_id LIKE 'sf:%'"
    ).fetchone()[0]
    if last_sf:
        last_ts = int(datetime.strptime(last_sf, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
        start_ts = max(now - MAX_HISTORY_DAYS * 86400, last_ts - OVERLAP_DAYS * 86400)
        print(f"Resuming: last SimpleFIN transaction on file is {last_sf}.")
    else:
        start_ts = now - days * 86400
        print(f"First SimpleFIN import: looking back {days} days.")

    try:
        sf_accounts, notices, n_requests = fetch_all(access_url, start_ts, now + 86400, fetch)
    except urllib.error.HTTPError as e:
        explain_http_error("asking SimpleFIN for transactions", e)
        return
    print(f"({n_requests} request(s) to SimpleFIN)")
    for message in sorted(notices):
        print(f"SimpleFIN notice: {message}")
    print()

    transfer_cat = None
    if apply:
        row = conn.execute("SELECT category_id FROM Categories WHERE category_name = 'Transfer'").fetchone()
        transfer_cat = row[0] if row else None

    total_new = 0
    for entry in sorted(sf_accounts.values(),
                        key=lambda x: (clean_org(x["info"].get("org", {}).get("name")), x["info"].get("name", ""))):
        info = entry["info"]
        org = clean_org(info.get("org", {}).get("name"))
        name = info.get("name", "")
        label = f"{org} | {name}"

        rule = rule_for(org, name)
        if rule is None:
            print(f"{label}\n   No rule for this account -- ignored. (Add one to ACCOUNT_RULES.)\n")
            continue
        institution, acct_type, mode = rule
        if mode == "skip":
            print(f"{label}\n   Skipped on purpose (rule says skip).\n")
            continue

        account_id, matched_by_id = find_account(conn, member_id, info["id"], institution, acct_type, with_sf_col)
        status = "existing account" if account_id else "new account"
        if apply:
            if account_id is None:
                cur = conn.execute(
                    "INSERT INTO Accounts (member_id, institution, account_type, simplefin_id, account_mask) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (member_id, institution, acct_type, info["id"], mask_of(name)),
                )
                account_id = cur.lastrowid
            elif not matched_by_id:
                conn.execute("UPDATE Accounts SET simplefin_id = ?, account_mask = ? WHERE account_id = ?",
                             (info["id"], mask_of(name), account_id))
            bal_date = to_date(info["balance-date"]) if info.get("balance-date") else to_date(now)
            conn.execute(
                "INSERT OR REPLACE INTO Balances (account_id, as_of_date, balance) VALUES (?, ?, ?)",
                (account_id, bal_date, float(info["balance"])),
            )

        print(f"{label}\n   -> {institution} / {acct_type} ({status}), mode: {mode}")
        if mode == "balance":
            print("   Balance saved. (Balance only -- no transactions kept for this account.)\n" if apply
                  else "   Would save balance only.\n")
            continue

        csv_lo, csv_hi = csv_window(conn, account_id)
        pending = before_cutoff = already = 0
        new_rows = []
        for t in entry["txns"].values():
            posted = t.get("posted") or 0
            if t.get("pending") or posted == 0:
                pending += 1
                continue
            txn_date = to_date(posted)
            if csv_lo and csv_lo <= txn_date <= csv_hi:
                before_cutoff += 1
                continue
            source_id = f"sf:{info['id']}:{t['id']}"
            if conn.execute("SELECT 1 FROM Transactions WHERE source_transaction_id = ?", (source_id,)).fetchone():
                already += 1
                continue
            amount = float(t["amount"])
            desc = (t.get("description") or "").strip()
            new_rows.append((txn_date, desc, amount, classify(acct_type, amount, desc), source_id))

        by_type = {}
        for _, _, amount, txn_type, _ in new_rows:
            c, s = by_type.get(txn_type, (0, 0.0))
            by_type[txn_type] = (c + 1, s + amount)

        if csv_lo:
            print(f"   Your CSV files already cover {csv_lo} to {csv_hi}; SimpleFIN rows in that range are skipped.")
        print(f"   SimpleFIN returned {len(entry['txns'])} | covered by CSV: {before_cutoff} | "
              f"already imported: {already} | pending skipped: {pending} | NEW: {len(new_rows)}")
        for txn_type in ("income", "expense", "transfer"):
            if txn_type in by_type:
                c, s = by_type[txn_type]
                print(f"      {txn_type:<9} {c:>3} rows  ${s:,.2f}")
        transfers = sorted({r[1][:60] for r in new_rows if r[3] == "transfer"})
        if transfers and not apply:
            print("      treated as transfers (check these look right):")
            for d in transfers[:12]:
                print(f"         - {d}")
            if len(transfers) > 12:
                print(f"         ... and {len(transfers) - 12} more")

        if apply:
            for txn_date, desc, amount, txn_type, source_id in new_rows:
                conn.execute(
                    """INSERT OR IGNORE INTO Transactions
                       (account_id, category_id, txn_date, description, amount, txn_type, source_transaction_id)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (account_id, transfer_cat if txn_type == "transfer" else None,
                     txn_date, desc, amount, txn_type, source_id),
                )
        total_new += len(new_rows)
        print()

    if apply:
        conn.commit()
        print(f"Done. {total_new} new transactions saved. Next: python categorize_transactions.py")
    else:
        conn.rollback()
        print(f"DRY RUN: {total_new} transactions would be added. Nothing was written.")
        print("If that looks right, run:  python import_simplefin.py --apply")
    conn.close()


if __name__ == "__main__":
    main()
