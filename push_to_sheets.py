"""
push_to_sheets.py

Reads transactions, holdings and balances out of the local database and
writes them into the "Demo Family Finance" Google Sheet:
  - Each member gets a transaction tab (Date/Account/Account Type/
    Description/Category/Amount/Type), an Investments tab (Northwind holdings),
    and a Balances tab (every saved balance snapshot, newest first).
  - The Aggregate tab has one row per member per MONTH, computed from the
    transactions of that month alone, with a Year column for annual totals.
    Net = Income + Expense (spending). Savings = money put into Savings-group
    categories (Northwind, Harborlight), shown separately and not counted as spending.
    Transfers are split: Internal (paired legs between tracked accounts) and
    External Net (unpaired legs: untracked accounts, missing data).
    The transaction tab marks each transfer row Internal or External.
  - "Data Freshness" lists every account with the date its data was last
    updated and a STALE flag when that is older than expected.
  - "<name> Spending" shows spending by category (rows) and month (columns),
    biggest category first, for finding what drove a month.
    It is rebuilt in full from the database on every run, so it always
    matches the data (history lives in the database, not the Sheet).

Run:  python push_to_sheets.py                 write to the Google Sheet
      python push_to_sheets.py --local DIR     write each tab as a CSV file in
                                               DIR instead (no Google login)
      add --as-of YYYY-MM-DD to judge data freshness as of that date

The Google Sheet version requires:
    pip install gspread google-auth
    - FINANCE_SHEET_ID environment variable set to the Sheet's ID
    - service_account.json in this same folder
    - that service account added as an Editor on the Demo Family Finance Sheet
"""

import csv
import os
import sqlite3
import sys
from datetime import date

DB_PATH = "family_finance.db"
CREDENTIALS_PATH = "service_account.json"
SHEET_ID = os.environ.get("FINANCE_SHEET_ID", "")

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

MEMBERS = ["Jordan"]

# Short display labels for the Account column in the Sheet.
# The database keeps full institution names; this is presentation-only.
INSTITUTION_LABELS = {
    "Maplebrook Credit Union": "MBCU",
    "Northwind Invest (Fabrikam Clearing)": "Northwind",
    "Cloudmere Bank": "Cloudmere",
    "Samplecard": "Samplecard",
    "Harborlight Brokerage": "Harborlight",
    "Pixelvest": "Pixelvest",
}

AGGREGATE_HEADER = ["Month", "Year", "Member", "Income", "Expense", "Net", "Savings",
                    "Internal Transfers", "External Net", "Portfolio Value"]
TRANSACTION_HEADER = ["Date", "Account", "Account Type", "Description", "Category", "Amount", "Type",
                      "Transfer Kind"]

FRESHNESS_HEADER = ["Status", "Member", "Account", "Source", "Last Updated", "Days Old", "Latest Transaction"]

# How old is too old, by how the account's data arrives.
STALE_DAYS_SIMPLEFIN = 10   # balances refresh every run; the scheduled run is weekly
STALE_DAYS_MANUAL = 45      # statement PDFs and CSV drops arrive about monthly

# A transfer leg is "internal" when an equal and opposite leg exists in a
# DIFFERENT tracked account within this many days (bank posting dates differ).
MATCH_WINDOW_DAYS = 5
HOLDINGS_HEADER = ["Symbol", "Name", "Shares", "Price", "Market Value", "As Of"]
BALANCES_HEADER = ["Date", "Account", "Account Type", "Balance"]


def short_institution(institution):
    return INSTITUTION_LABELS.get(institution, institution)


def has_column(conn, table, column):
    return any(r[1] == column for r in conn.execute(f"PRAGMA table_info({table})"))


def has_table(conn, table):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone() is not None


def duplicate_account_kinds(conn, first_name):
    """(institution, type) pairs where the member has 2+ accounts, e.g. two Cloudmere savings.
    Only those get the account's last digits added, so they can be told apart."""
    rows = conn.execute("""
        SELECT a.institution, a.account_type, COUNT(*)
        FROM Accounts a JOIN Family_Members fm ON a.member_id = fm.member_id
        WHERE fm.first_name = ?
        GROUP BY a.institution, a.account_type
    """, (first_name,)).fetchall()
    return {(i, t) for i, t, n in rows if n > 1}


def type_label(institution, account_type, mask, duplicates):
    if mask and (institution, account_type) in duplicates:
        return f"{account_type} ({mask})"
    return account_type


def get_transfer_matches(conn, first_name):
    """Pair up transfer legs between the member's tracked accounts.

    Returns the set of transaction_ids that are INTERNAL (they have an equal
    and opposite leg in another tracked account within MATCH_WINDOW_DAYS).
    Every other transfer is EXTERNAL: money to or from an account that isn't
    tracked (or a leg that hasn't been imported yet). Greedy, closest date
    first, each leg used once."""
    rows = conn.execute("""
        SELECT t.transaction_id, t.account_id, t.txn_date, t.amount
        FROM Transactions t
        JOIN Accounts a ON t.account_id = a.account_id
        JOIN Family_Members fm ON a.member_id = fm.member_id
        WHERE fm.first_name = ? AND t.txn_type = 'transfer'
        ORDER BY t.txn_date, t.transaction_id
    """, (first_name,)).fetchall()

    outs = [r for r in rows if r[3] < 0]
    ins = [r for r in rows if r[3] > 0]
    used, matched = set(), set()
    for tid, acct, txn_date, amount in outs:
        d0 = date.fromisoformat(txn_date)
        best, best_gap = None, None
        for r in ins:
            if r[0] in used or r[1] == acct or abs(r[3] + amount) > 0.005:
                continue
            gap = abs((date.fromisoformat(r[2]) - d0).days)
            if gap <= MATCH_WINDOW_DAYS and (best_gap is None or gap < best_gap):
                best, best_gap = r, gap
        if best:
            used.add(best[0])
            matched.update((tid, best[0]))
    return matched


def get_member_transactions(conn, first_name):
    mask_sql = "a.account_mask" if has_column(conn, "Accounts", "account_mask") else "NULL"
    rows = conn.execute(f"""
        SELECT t.txn_date, a.institution, a.account_type, {mask_sql}, t.description,
               COALESCE(c.category_name, 'Uncategorized'), t.amount, t.txn_type, t.transaction_id
        FROM Transactions t
        JOIN Accounts a ON t.account_id = a.account_id
        JOIN Family_Members fm ON a.member_id = fm.member_id
        LEFT JOIN Categories c ON t.category_id = c.category_id
        WHERE fm.first_name = ?
        ORDER BY t.txn_date, t.transaction_id
    """, (first_name,)).fetchall()
    dupes = duplicate_account_kinds(conn, first_name)
    internal = get_transfer_matches(conn, first_name)

    def kind(txn_type, tid):
        if txn_type != "transfer":
            return ""
        return "Internal" if tid in internal else "External"

    return [
        (txn_date, short_institution(inst), type_label(inst, acct_type, mask, dupes),
         description, category, amount, txn_type, kind(txn_type, tid))
        for txn_date, inst, acct_type, mask, description, category, amount, txn_type, tid in rows
    ]


def get_monthly_summary(conn, first_name):
    """Each month on its own: income, expense, savings, internal, external.

    'expense' is real spending. Money moved into Savings-group categories
    (Investments & Savings: Northwind, Harborlight) is reported separately as
    'savings' (a positive number = amount put away), so saving isn't
    mistaken for spending.

    Transfers are split in two:
      internal = money moved between tracked accounts (gross amount moved,
                 counted once per pair, in the month of the receiving leg).
                 The two legs cancel, so this never changes net worth.
      external = NET of unpaired transfer legs: money that crossed the edge
                 of the tracked accounts (untracked accounts, or a
                 leg missing from the data). Positive = money came in."""
    rows = conn.execute("""
        SELECT substr(t.txn_date, 1, 7), t.txn_type, COALESCE(c.category_group, ''), SUM(t.amount)
        FROM Transactions t
        JOIN Accounts a ON t.account_id = a.account_id
        JOIN Family_Members fm ON a.member_id = fm.member_id
        LEFT JOIN Categories c ON t.category_id = c.category_id
        WHERE fm.first_name = ? AND t.txn_type != 'transfer'
        GROUP BY 1, 2, 3
    """, (first_name,)).fetchall()
    months = {}

    def entry_for(month):
        return months.setdefault(month, {"income": 0.0, "expense": 0.0, "savings": 0.0,
                                         "internal": 0.0, "external": 0.0})

    for month, txn_type, group, total in rows:
        entry = entry_for(month)
        total = total or 0.0
        if txn_type == "expense" and group == "Savings":
            entry["savings"] += -total
        else:
            entry[txn_type] = entry.get(txn_type, 0.0) + total

    internal_ids = get_transfer_matches(conn, first_name)
    transfers = conn.execute("""
        SELECT t.transaction_id, substr(t.txn_date, 1, 7), t.amount
        FROM Transactions t
        JOIN Accounts a ON t.account_id = a.account_id
        JOIN Family_Members fm ON a.member_id = fm.member_id
        WHERE fm.first_name = ? AND t.txn_type = 'transfer'
    """, (first_name,)).fetchall()
    for tid, month, amount in transfers:
        entry = entry_for(month)
        if tid in internal_ids:
            if amount > 0:
                entry["internal"] += amount
        else:
            entry["external"] += amount
    return months


def get_spending_matrix(conn, first_name):
    """Spending by category and month (positive = money spent).

    Same rule as the Aggregate Expense column: real expenses only, so
    Savings-group categories (Northwind, Harborlight) and transfers are left out.
    Returns (header, rows): categories down the side, months across, a Total
    column, biggest spender first, and a Total row at the bottom."""
    rows = conn.execute("""
        SELECT substr(t.txn_date, 1, 7), COALESCE(c.category_name, 'Uncategorized'), SUM(t.amount)
        FROM Transactions t
        JOIN Accounts a ON t.account_id = a.account_id
        JOIN Family_Members fm ON a.member_id = fm.member_id
        LEFT JOIN Categories c ON t.category_id = c.category_id
        WHERE fm.first_name = ? AND t.txn_type = 'expense'
          AND COALESCE(c.category_group, '') != 'Savings'
        GROUP BY 1, 2
    """, (first_name,)).fetchall()
    months = sorted({m for m, _, _ in rows})
    by_cat = {}
    for month, category, total in rows:
        by_cat.setdefault(category, {})[month] = -(total or 0.0)

    ordered = sorted(by_cat, key=lambda c: -sum(by_cat[c].values()))
    header = ["Category"] + months + ["Total"]
    out = []
    for category in ordered:
        vals = [round(by_cat[category].get(m, 0.0), 2) for m in months]
        out.append([category] + vals + [round(sum(vals), 2)])
    col_totals = [round(sum(r[i + 1] for r in out), 2) for i in range(len(months))]
    out.append(["Total"] + col_totals + [round(sum(col_totals), 2)])
    return header, out


def get_data_freshness(conn, members, today=None):
    """One row per account: how recent is its data, and is that too old?

    'Last Updated' depends on how the account's data arrives:
      SimpleFIN accounts  -> date of the latest balance snapshot (written every
                             run, even when no new transactions happened)
      Northwind (statement)   -> date of the latest holdings statement
      CSV / manual        -> date of the latest transaction
    Stale accounts sort to the top."""
    today = today or date.today()
    mask_sql = "a.account_mask" if has_column(conn, "Accounts", "account_mask") else "NULL"
    sf_sql = "a.simplefin_id" if has_column(conn, "Accounts", "simplefin_id") else "NULL"
    has_bal, has_hold = has_table(conn, "Balances"), has_table(conn, "Holdings")
    marks = ",".join("?" * len(members))
    accounts = conn.execute(f"""
        SELECT a.account_id, fm.first_name, a.institution, a.account_type, {mask_sql}, {sf_sql}
        FROM Accounts a JOIN Family_Members fm ON a.member_id = fm.member_id
        WHERE fm.first_name IN ({marks})
        ORDER BY fm.first_name, a.institution, a.account_type, a.account_id
    """, list(members)).fetchall()

    def latest(sql, account_id):
        return conn.execute(sql, (account_id,)).fetchone()[0]

    dupes = {name: duplicate_account_kinds(conn, name) for name in members}
    rows = []
    for account_id, member, inst, acct_type, mask, simplefin_id in accounts:
        last_txn = latest("SELECT MAX(txn_date) FROM Transactions WHERE account_id = ?", account_id)
        last_bal = latest("SELECT MAX(as_of_date) FROM Balances WHERE account_id = ?", account_id) if has_bal else None
        last_hold = latest("SELECT MAX(as_of_date) FROM Holdings WHERE account_id = ?", account_id) if has_hold else None

        if last_hold:
            source, updated, limit = "Statement PDF", last_hold, STALE_DAYS_MANUAL
        elif simplefin_id:
            source, updated, limit = "SimpleFIN", last_bal or last_txn, STALE_DAYS_SIMPLEFIN
        else:
            source, updated, limit = "CSV / manual", last_txn, STALE_DAYS_MANUAL

        if updated:
            age = (today - date.fromisoformat(updated)).days
            status = "STALE" if age > limit else "OK"
        else:
            age, status = "", "No data"
        label = f"{short_institution(inst)} {type_label(inst, acct_type, mask, dupes[member])}"
        rows.append([status, member, label, source, updated or "", age, last_txn or ""])

    order = {"STALE": 0, "No data": 1, "OK": 2}
    rows.sort(key=lambda r: (order[r[0]], -(r[5] if r[5] != "" else 0)))
    return rows


def get_member_holdings(conn, first_name):
    return conn.execute("""
        SELECT h.symbol, h.name, h.shares, h.price, h.market_value, h.as_of_date
        FROM Holdings h
        JOIN Accounts a ON h.account_id = a.account_id
        JOIN Family_Members fm ON a.member_id = fm.member_id
        WHERE fm.first_name = ?
        ORDER BY h.as_of_date DESC, h.market_value DESC
    """, (first_name,)).fetchall()


def get_portfolio_snapshots(conn, first_name):
    """[(as_of_date, total market value), ...] oldest first."""
    return conn.execute("""
        SELECT h.as_of_date, SUM(h.market_value)
        FROM Holdings h
        JOIN Accounts a ON h.account_id = a.account_id
        JOIN Family_Members fm ON a.member_id = fm.member_id
        WHERE fm.first_name = ?
        GROUP BY h.as_of_date
        ORDER BY h.as_of_date
    """, (first_name,)).fetchall()


def portfolio_value_for_month(month, snapshots):
    """Latest known portfolio value as of the end of that month (0 if none yet)."""
    value = 0.0
    for as_of_date, total in snapshots:
        if as_of_date <= f"{month}-31":
            value = total or 0.0
    return value


def get_member_balances(conn, first_name):
    if not has_table(conn, "Balances"):
        return []
    mask_sql = "a.account_mask" if has_column(conn, "Accounts", "account_mask") else "NULL"
    rows = conn.execute(f"""
        SELECT b.as_of_date, a.institution, a.account_type, {mask_sql}, b.balance
        FROM Balances b
        JOIN Accounts a ON b.account_id = a.account_id
        JOIN Family_Members fm ON a.member_id = fm.member_id
        WHERE fm.first_name = ?
        ORDER BY b.as_of_date DESC, a.institution, a.account_type, a.account_id
    """, (first_name,)).fetchall()
    dupes = duplicate_account_kinds(conn, first_name)
    return [
        (as_of, short_institution(inst), type_label(inst, acct_type, mask, dupes), balance)
        for as_of, inst, acct_type, mask, balance in rows
    ]


def put_rows(sheet, tab_name, header, rows):
    """Create the tab if needed, then replace its whole contents.
    When sheet is a folder path, write the tab there as a CSV file instead."""
    if isinstance(sheet, str):
        with open(os.path.join(sheet, f"{tab_name}.csv"), "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerows([header] + [list(row) for row in rows])
        return

    import gspread
    try:
        worksheet = sheet.worksheet(tab_name)
    except gspread.WorksheetNotFound:
        worksheet = sheet.add_worksheet(title=tab_name, rows=1000, cols=len(header))

    data = [header] + [list(row) for row in rows]
    worksheet.clear()
    worksheet.resize(rows=len(data) + 50, cols=len(header))  # history grows; never run out of grid
    worksheet.update(data)


def build_aggregate_rows(member_summaries, member_snapshots):
    rows = []
    for first_name, months in member_summaries.items():
        snapshots = member_snapshots.get(first_name, [])
        for month in sorted(months):
            totals = months[month]
            income, expense = totals.get("income", 0.0), totals.get("expense", 0.0)
            rows.append([
                month, int(month[:4]), first_name,
                round(income, 2), round(expense, 2), round(income + expense, 2),
                round(totals.get("savings", 0.0), 2),
                round(totals.get("internal", 0.0), 2),
                round(totals.get("external", 0.0), 2),
                round(portfolio_value_for_month(month, snapshots), 2),
            ])
    rows.sort(key=lambda r: (r[0], r[2]))
    return rows


def open_google_sheet():
    import gspread
    from google.oauth2.service_account import Credentials

    if not SHEET_ID:
        raise SystemExit("Set FINANCE_SHEET_ID first, or use --local DIR to write CSV files.")
    creds = Credentials.from_service_account_file(CREDENTIALS_PATH, scopes=SCOPES)
    client = gspread.authorize(creds)
    return client.open_by_key(SHEET_ID)


def main():
    today = None
    if "--as-of" in sys.argv:
        today = date.fromisoformat(sys.argv[sys.argv.index("--as-of") + 1])
    if "--local" in sys.argv:
        sheet = sys.argv[sys.argv.index("--local") + 1]
        os.makedirs(sheet, exist_ok=True)
    else:
        sheet = open_google_sheet()

    conn = sqlite3.connect(DB_PATH)
    member_summaries, member_snapshots = {}, {}

    for first_name in MEMBERS:
        rows = get_member_transactions(conn, first_name)
        put_rows(sheet, first_name, TRANSACTION_HEADER, rows)
        member_summaries[first_name] = get_monthly_summary(conn, first_name)
        print(f"Wrote {len(rows)} transactions to {first_name}'s tab")

        holdings = get_member_holdings(conn, first_name)
        put_rows(sheet, f"{first_name} Investments", HOLDINGS_HEADER, holdings)
        member_snapshots[first_name] = get_portfolio_snapshots(conn, first_name)
        latest = member_snapshots[first_name][-1][1] if member_snapshots[first_name] else 0.0
        print(f"Wrote {len(holdings)} holdings to {first_name} Investments (latest value: ${latest:,.2f})")

        balances = get_member_balances(conn, first_name)
        if balances:
            put_rows(sheet, f"{first_name} Balances", BALANCES_HEADER, balances)
            print(f"Wrote {len(balances)} balance rows to {first_name} Balances")

        spend_header, spend_rows = get_spending_matrix(conn, first_name)
        put_rows(sheet, f"{first_name} Spending", spend_header, spend_rows)
        print(f"Wrote {len(spend_rows) - 1} categories x {len(spend_header) - 2} months to {first_name} Spending")

    freshness = get_data_freshness(conn, MEMBERS, today)
    put_rows(sheet, "Data Freshness", FRESHNESS_HEADER, freshness)
    stale = [r for r in freshness if r[0] != "OK"]
    print(f"Data Freshness: {len(freshness)} accounts, {len(stale)} need attention")
    for r in stale:
        print(f"  {r[0]}: {r[2]} ({r[3]}), last updated {r[4] or 'never'}")

    aggregate_rows = build_aggregate_rows(member_summaries, member_snapshots)
    put_rows(sheet, "Aggregate", AGGREGATE_HEADER, aggregate_rows)
    print(f"Aggregate tab rebuilt: {len(aggregate_rows)} member-months")

    conn.close()


if __name__ == "__main__":
    main()
