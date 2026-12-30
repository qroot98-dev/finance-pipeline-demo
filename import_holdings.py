"""
import_holdings.py

Scans the "Northwind Statements" folder (inside this one) for brokerage statement PDFs and loads each
holding (one row per security, as of the statement's closing date) into
the Holdings table.

Unlike the bank CSVs, this is a snapshot, not a transaction -- it doesn't
record what happened, it records what you owned and what it was worth on
one specific date. A new statement each month adds a new snapshot rather
than replacing the old one, so the history builds up over time.

Requires: pip install pdfplumber
"""

import os
import re
import sqlite3
from datetime import datetime

import pdfplumber

DB_PATH = "family_finance.db"
STATEMENT_DIR = "Northwind Statements"

HOLDING_PATTERN = re.compile(
    r'^(.+?)\s+([A-Z][A-Z0-9]{0,5})\s+C\s+([\d,]+\.?\d*)\s+\$?([\d,]+\.?\d*)\s+\$?([\d,]+\.?\d*)'
)
PERIOD_PATTERN = re.compile(r'(\w+ \d{1,2}, \d{4}) - (\w+ \d{1,2}, \d{4})')

# Newer statement layout (from September 2026): "Statement Date: 2026-09-01 - 2026-09-30",
# holding lines without the "C" account-type column, cash only in the summary.
NEW_PERIOD_PATTERN = re.compile(r'Statement Date:\s*(\d{4}-\d{2}-\d{2})\s*-\s*(\d{4}-\d{2}-\d{2})')
NEW_HOLDING_PATTERN = re.compile(
    r'^(.+?)\s+([A-Z][A-Z0-9.\-]{0,6})\s+([\d,]+\.?\d*)\s+([\d,]+\.?\d*)\s+([\d,]+\.?\d*)'
    r'\s+([\d,]+\.\d{2})\s+[\d,]+\.\d{2}\s+-?[\d,.]+\s+-?[\d,.]+$'
)
NEW_FDIC_PATTERN = re.compile(r'Total FDIC Insured Bank Deposits?\s+\$?([\d,]+\.\d{2})')
NEW_TOTAL_PATTERN = re.compile(r'Total Net Worth\s+\$?[\d,]+\.\d{2}\s+\$?([\d,]+\.\d{2})')
OLD_TOTAL_PATTERN = re.compile(r'TOTAL PRICED PORTFOLIO\s+\$?[\d,]+\.\d{2}\s+\$?([\d,]+\.\d{2})')

CASH_SYMBOL = "CASHX"                      # the FDIC sweep; the old statements listed it as a holding
CASH_NAME = "SAMPLE CASH SWEEP PROGRAM"
TOTAL_TOLERANCE = 1.00                     # warn if parsed total is off by more than this


def find_statements(statement_dir=STATEMENT_DIR, loose_dir="."):
    """(statement PDFs in the Northwind Statements folder, PDFs left loose in the main folder)."""
    def pdfs_in(folder):
        if not os.path.isdir(folder):
            return []
        return sorted(os.path.join(folder, f) for f in os.listdir(folder) if f.lower().endswith(".pdf"))

    return pdfs_in(statement_dir), pdfs_in(loose_dir)


def get_account_id(conn):
    cur = conn.cursor()
    cur.execute("""
        SELECT a.account_id FROM Accounts a
        JOIN Family_Members fm ON a.member_id = fm.member_id
        WHERE fm.first_name = 'Jordan' AND a.institution = 'Northwind Invest (Fabrikam Clearing)'
    """)
    row = cur.fetchone()
    return row[0] if row else None


def get_period_end(pdf):
    """Statement closing date (ISO), from either layout. Searches every page,
    because some months start with a privacy-notice page."""
    for page in pdf.pages:
        text = page.extract_text() or ""
        m = NEW_PERIOD_PATTERN.search(text)
        if m:
            return m.group(2)
        m = PERIOD_PATTERN.search(text)
        if m:
            return datetime.strptime(m.group(2), "%B %d, %Y").date().isoformat()
    return None


def _num(text):
    return float(text.replace(",", "").replace("$", ""))


def extract_holdings(pdf):
    """Returns (holdings, statement_total). statement_total is what the statement
    itself says the account is worth (None if not found), used as a cross-check."""
    holdings = []
    statement_total = None
    new_layout_pages = []

    for page in pdf.pages:
        text = page.extract_text() or ""
        lines = [ln.strip() for ln in text.split("\n")]

        m = NEW_TOTAL_PATTERN.search(text) or OLD_TOTAL_PATTERN.search(text)
        if m and statement_total is None:
            statement_total = _num(m.group(1))

        # older layout: lines carry a "C" account-type column
        for line in lines:
            m = HOLDING_PATTERN.match(line)
            if m:
                name, symbol, shares, price, value = m.groups()
                holdings.append((symbol, name.strip(), _num(shares), _num(price), _num(value)))

        # newer layout: only inside the PORTFOLIO section, never the trading/activity pages
        if any(ln.startswith("PORTFOLIO") for ln in lines) and "Description Symbol Quantity" in text:
            new_layout_pages.append(lines)

    for lines in new_layout_pages:
        for line in lines:
            if line.startswith("TRADING ACTIVITIES"):
                break
            m = NEW_HOLDING_PATTERN.match(line)
            if m:
                name, symbol, shares, _loan, price, value = m.groups()
                holdings.append((symbol, name.strip(), _num(shares), _num(price), _num(value)))

    # Newer layout shows the cash sweep only in the summary; add it the way the
    # older statements listed it, so Portfolio Value stays comparable month to month.
    if new_layout_pages and not any(h[0] == CASH_SYMBOL for h in holdings):
        for page in pdf.pages:
            m = NEW_FDIC_PATTERN.search(page.extract_text() or "")
            if m:
                cash = _num(m.group(1))
                holdings.append((CASH_SYMBOL, CASH_NAME, cash, 1.0, cash))
                break

    return holdings, statement_total


def import_pdf(conn, path, account_id):
    with pdfplumber.open(path) as pdf:
        as_of_date = get_period_end(pdf)
        if as_of_date is None:
            print(f"  Skipping {path} -- couldn't find the statement period")
            return 0, 0

        holdings, statement_total = extract_holdings(pdf)

    if not holdings:
        print(f"  WARNING: no holdings found in {path} -- the statement format may have changed")
        return 0, 0

    cur = conn.cursor()
    inserted, skipped = 0, 0
    for symbol, name, shares, price, value in holdings:
        cur.execute(
            """INSERT OR IGNORE INTO Holdings
               (account_id, symbol, name, shares, price, market_value, as_of_date)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (account_id, symbol, name, shares, price, value, as_of_date)
        )
        if cur.rowcount == 0:
            skipped += 1
        else:
            inserted += 1

    parsed_total = sum(h[4] for h in holdings)
    if statement_total is not None and abs(parsed_total - statement_total) > TOTAL_TOLERANCE:
        print(f"  WARNING: {path}: holdings add up to ${parsed_total:,.2f} but the statement says "
              f"${statement_total:,.2f} -- some holdings may not have been read")
    return inserted, skipped, as_of_date, parsed_total


def main():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON;")

    account_id = get_account_id(conn)
    if account_id is None:
        print("No Northwind account found -- run setup_database.py first.")
        return

    statements, loose = find_statements()
    if not os.path.isdir(STATEMENT_DIR):
        print(f'No "{STATEMENT_DIR}" folder found -- create it and put statement PDFs inside.')
    if loose:
        print(f'Note: {len(loose)} PDF(s) in the main folder are being ignored: '
              f'{", ".join(loose)} -- move them into "{STATEMENT_DIR}".')

    for path in statements:
        result = import_pdf(conn, path, account_id)
        if len(result) == 4:
            inserted, skipped, as_of_date, total_value = result
            print(f"{path}: {inserted} new holdings, {skipped} already recorded "
                  f"(as of {as_of_date}, total value ${total_value:,.2f})")

    conn.commit()
    conn.close()


if __name__ == "__main__":
    main()
