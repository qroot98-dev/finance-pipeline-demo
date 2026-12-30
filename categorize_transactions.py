"""
categorize_transactions.py

Looks at every non-transfer transaction and makes sure it has the right
category for the patterns below -- including rows that were Uncategorized
or filed under an older rule, so adding or changing a pattern and re-running
fixes the whole history, not just new rows. Transfers are already tagged by the importers and are left alone. Income rows
go straight to the "Income" category -- no need to pattern-match a
depositor's name. Everything else (expenses) gets matched against regex
patterns built from merchants that have actually shown up in the (fictional) sample data.

Payments to and from a roommate who splits the rent are filed under Rent.

Also owns the top-level grouping for every category: each category_name
belongs to one of four groups -- Income, Expenses, Savings, Transfers --
so the dashboard can show a quick holistic snapshot without digging into
every sub-category. This runs every time and self-corrects any category
whose group doesn't match, so it's safe to re-run as the scheme evolves.
"""

import re
import sqlite3

DB_PATH = "family_finance.db"

CATEGORY_PATTERNS = {
    "Fees & Interest": [r"\bFEE\b", r"INTEREST CHARGE"],
    "Groceries": [r"GREENBASKET", r"SUNNY ACRE MARKET", r"PANTRY LANE"],
    "Dining": [r"TAQUERIA", r"NOODLE HARBOR", r"COPPER KETTLE", r"BLUE FINCH CAFE"],
    "Subscriptions": [r"STREAMLY", r"CLOUDNOTE PRO", r"TUNEBOX"],
    "Venture Spending": [r"PRINTWORKS DEMO", r"FORMFILER"],
    "Education": [r"BRIGHTPATH"],
    "Auto & Fuel": [r"QUIKFUEL", r"PARKRIGHT", r"TIRE BARN"],
    "Rent": [r"RENTWELL"],
    "Health & Fitness": [r"WELLSPRING CLINIC", r"IRON LARK GYM"],
    "Personal Care": [r"SNIP STUDIO"],
    "Shopping": [r"EVERYSHOP", r"HOMEWARD HARDWARE", r"THREADHOUSE"],
    "Debt & Loans": [r"SAMPLECARD EPAYMENT"],
    "Investments & Savings": [r"HARBORLIGHT", r"NORTHWIND INVEST"],
}

# A payment to a card we track in FULL is a transfer, not spending -- the
# card's own purchases are the spending. Without this, spending is counted
# twice (once as the card purchase, once as the payment from checking).
# Applies from the date that card's own transactions begin in the database.
# (regex on the payment's description, institution name of the card)
CARD_PAYMENT_RULES = [
    (r"SAMPLECARD EPAYMENT", "Samplecard"),
]

# Every category's top-level group. This is the single source of truth --
# it both creates missing categories and corrects the group on existing
# ones, so changing a mapping here and re-running fixes the whole database.
CATEGORY_GROUPS = {
    "Income": "Income",
    "Transfer": "Transfers",
    "Groceries": "Expenses",
    "Dining": "Expenses",
    "Subscriptions": "Expenses",
    "Auto & Fuel": "Expenses",
    "Rent": "Expenses",
    "Health & Fitness": "Expenses",
    "Shopping": "Expenses",
    "Debt & Loans": "Expenses",
    "Investments & Savings": "Savings",
    "Fees & Interest": "Expenses",
    "Venture Spending": "Expenses",
    "Education": "Expenses",
    "Personal Care": "Expenses",
    "Uncategorized": "Expenses",
}


# Old name -> new name. Renamed in place, so rows already filed under the old
# name follow along instead of being left on an empty category.
RENAMED_CATEGORIES = {"Business": "Venture Spending"}


def ensure_categories(conn):
    cur = conn.cursor()
    for old, new in RENAMED_CATEGORIES.items():
        has_old = cur.execute("SELECT 1 FROM Categories WHERE category_name = ?", (old,)).fetchone()
        has_new = cur.execute("SELECT 1 FROM Categories WHERE category_name = ?", (new,)).fetchone()
        if has_old and not has_new:
            cur.execute("UPDATE Categories SET category_name = ? WHERE category_name = ?", (new, old))
            print(f"Renamed category '{old}' to '{new}'")
    for name, group in CATEGORY_GROUPS.items():
        cur.execute("SELECT category_id, category_group FROM Categories WHERE category_name = ?", (name,))
        row = cur.fetchone()
        if row is None:
            cur.execute(
                "INSERT INTO Categories (category_name, category_group) VALUES (?, ?)",
                (name, group)
            )
        elif row[1] != group:
            cur.execute(
                "UPDATE Categories SET category_group = ? WHERE category_id = ?",
                (group, row[0])
            )
            print(f"Corrected group for '{name}': now '{group}'")


def get_category_ids(conn):
    cur = conn.cursor()
    cur.execute("SELECT category_id, category_name FROM Categories")
    return {name: cid for cid, name in cur.fetchall()}


# Rent split with a roommate. Money sent to them is your share of the rent, and
# money they send you is their share of rent you pay, so it lowers your rent
# cost instead of counting as income. Both directions become Rent expense rows
# (money received is a positive expense, like a refund).
RENT_SHARE_PATTERNS = [r"CASEY MORGAN"]
RENT_SHARE_RE = re.compile("|".join(RENT_SHARE_PATTERNS), re.IGNORECASE)
# Not rent even if the name appears: fees, and advance notices of an ACH.
NOT_RENT_SHARE_RE = re.compile(r"\bfee\b|future amount", re.IGNORECASE)

# Money moving between your own accounts at other banks is a transfer, never
# income or expense. Matches existing rows too, so rows imported before this
# rule existed get fixed.
INTERNAL_MOVE_PATTERNS = [r"JORDAN RIVERS"]


def is_rent_share(description):
    return bool(RENT_SHARE_RE.search(description)) and not NOT_RENT_SHARE_RE.search(description)


def retag_rent_shares(conn):
    """Make every rent-share row an expense, however the importer typed it."""
    rows = conn.execute("SELECT transaction_id, description FROM Transactions "
                        "WHERE txn_type != 'expense'").fetchall()
    ids = [(tid,) for tid, description in rows if is_rent_share(description)]
    conn.executemany("UPDATE Transactions SET txn_type = 'expense' WHERE transaction_id = ?", ids)
    return len(ids)


def retag_internal_moves(conn, transfer_id):
    """Re-label income/expense rows that are really moves between accounts."""
    cur = conn.cursor()
    regexes = [re.compile(p, re.IGNORECASE) for p in INTERNAL_MOVE_PATTERNS]
    cur.execute("SELECT transaction_id, description, txn_type, amount FROM Transactions "
                "WHERE txn_type IN ('income', 'expense')")
    counts = {"income": [0, 0.0], "expense": [0, 0.0]}
    for transaction_id, description, txn_type, amount in cur.fetchall():
        if any(r.search(description) for r in regexes) and not is_rent_share(description):
            cur.execute(
                "UPDATE Transactions SET txn_type = 'transfer', category_id = ? WHERE transaction_id = ?",
                (transfer_id, transaction_id),
            )
            counts[txn_type][0] += 1
            counts[txn_type][1] += amount
    return counts


def retag_card_payments(conn, transfer_id):
    """Turn payments to fully-tracked cards into transfers. Safe to re-run."""
    cur = conn.cursor()
    retagged = 0
    for pattern, institution in CARD_PAYMENT_RULES:
        first = cur.execute("""
            SELECT MIN(t.txn_date) FROM Transactions t
            JOIN Accounts a ON t.account_id = a.account_id
            WHERE a.institution = ?
        """, (institution,)).fetchone()[0]
        if first is None:
            continue
        regex = re.compile(pattern, re.IGNORECASE)
        cur.execute("""
            SELECT transaction_id, description FROM Transactions
            WHERE txn_type = 'expense' AND txn_date >= ?
        """, (first,))
        for transaction_id, description in cur.fetchall():
            if regex.search(description):
                cur.execute(
                    "UPDATE Transactions SET txn_type = 'transfer', category_id = ? WHERE transaction_id = ?",
                    (transfer_id, transaction_id),
                )
                retagged += 1
    return retagged


def match_category(description, compiled_patterns):
    # Card descriptors often carry a '*' ("CLOUDNOTE *PRO").
    # Try the text as-is, and also with '*' and repeated spaces flattened to one
    # space, so a pattern written either way matches.
    flattened = re.sub(r"[\s*]+", " ", description)
    for category_name, patterns in compiled_patterns.items():
        for pattern in patterns:
            if pattern.search(description) or pattern.search(flattened):
                return category_name
    return None


def main():
    conn = sqlite3.connect(DB_PATH)
    ensure_categories(conn)
    conn.commit()

    category_ids = get_category_ids(conn)
    uncategorized_id = category_ids["Uncategorized"]
    income_id = category_ids.get("Income")

    compiled_patterns = {
        name: [re.compile(p, re.IGNORECASE) for p in patterns]
        for name, patterns in CATEGORY_PATTERNS.items()
    }

    rent_shares = retag_rent_shares(conn)
    if rent_shares:
        print(f"Rent split with roommate re-labelled as rent: {rent_shares} rows")

    moves = retag_internal_moves(conn, category_ids["Transfer"])
    for kind, (n, total) in moves.items():
        if n:
            print(f"Moves between your own accounts re-labelled as transfers "
                  f"(were counted as {kind}): {n} rows, ${total:,.2f}")

    retagged = retag_card_payments(conn, category_ids["Transfer"])
    if retagged:
        print(f"Card payments re-labelled as transfers (spending already counted on the card): {retagged}")

    cur = conn.cursor()
    cur.execute("""
        SELECT transaction_id, description, txn_type, category_id FROM Transactions
        WHERE txn_type != 'transfer'
    """)
    rows = cur.fetchall()

    newly_categorized, moved = {}, {}
    for transaction_id, description, txn_type, current_id in rows:
        if txn_type == "income" and income_id is not None:
            target_id, label = income_id, "Income"
        else:
            matched_name = ("Rent" if is_rent_share(description)
                            else match_category(description, compiled_patterns))
            target_id = category_ids[matched_name] if matched_name else uncategorized_id
            label = matched_name or "Uncategorized"

        if current_id == target_id:
            continue
        cur.execute(
            "UPDATE Transactions SET category_id = ? WHERE transaction_id = ?",
            (target_id, transaction_id)
        )
        if current_id is None or current_id == uncategorized_id:
            newly_categorized[label] = newly_categorized.get(label, 0) + 1
        else:
            moved[label] = moved.get(label, 0) + 1

    remaining = cur.execute(
        "SELECT COUNT(*) FROM Transactions WHERE category_id = ?", (uncategorized_id,)
    ).fetchone()[0]
    conn.commit()
    conn.close()

    if newly_categorized:
        print(f"Categorized {sum(newly_categorized.values())} transactions:")
        for label, count in sorted(newly_categorized.items(), key=lambda x: -x[1]):
            print(f"  {label}: {count}")
    if moved:
        print(f"Moved {sum(moved.values())} already-categorized transactions to a new category:")
        for label, count in sorted(moved.items(), key=lambda x: -x[1]):
            print(f"  now {label}: {count}")
    if not newly_categorized and not moved:
        print("Nothing to change.")
    print(f"Still uncategorized: {remaining}")


if __name__ == "__main__":
    main()
