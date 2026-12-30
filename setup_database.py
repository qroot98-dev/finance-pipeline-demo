"""
setup_database.py

Run this ONCE to create the family finance database and seed it with
fictional demo accounts. Safe to re-run -- it checks before seeding again.
"""

import sqlite3

DB_PATH = "family_finance.db"


def create_schema(conn):
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS Family_Members (
        member_id INTEGER PRIMARY KEY AUTOINCREMENT,
        first_name TEXT NOT NULL,
        relationship TEXT,
        birth_date DATE
    );

    CREATE TABLE IF NOT EXISTS Accounts (
        account_id INTEGER PRIMARY KEY AUTOINCREMENT,
        member_id INTEGER REFERENCES Family_Members(member_id),
        institution TEXT,
        account_type TEXT
    );

    CREATE TABLE IF NOT EXISTS Categories (
        category_id INTEGER PRIMARY KEY AUTOINCREMENT,
        category_name TEXT,
        category_group TEXT
    );

    CREATE TABLE IF NOT EXISTS Transactions (
        transaction_id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id INTEGER REFERENCES Accounts(account_id),
        category_id INTEGER REFERENCES Categories(category_id),
        txn_date DATE,
        description TEXT,
        amount DECIMAL(10,2),
        txn_type TEXT,
        source_transaction_id TEXT
    );

    CREATE UNIQUE INDEX IF NOT EXISTS idx_txn_source_id
        ON Transactions(source_transaction_id);

    CREATE TABLE IF NOT EXISTS Holdings (
        holding_id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id INTEGER REFERENCES Accounts(account_id),
        symbol TEXT,
        name TEXT,
        shares DECIMAL(14,6),
        price DECIMAL(12,4),
        market_value DECIMAL(12,2),
        as_of_date DATE
    );

    CREATE UNIQUE INDEX IF NOT EXISTS idx_holdings_unique
        ON Holdings(account_id, symbol, as_of_date);

    CREATE TABLE IF NOT EXISTS Statements (
        statement_id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id INTEGER REFERENCES Accounts(account_id),
        period_start DATE,
        period_end DATE,
        closing_balance DECIMAL(10,2)
    );
    """)


def seed_demo_accounts(conn):
    cur = conn.cursor()

    cur.execute("SELECT member_id FROM Family_Members WHERE first_name = 'Jordan'")
    row = cur.fetchone()
    if row is None:
        cur.execute(
            "INSERT INTO Family_Members (first_name, relationship, birth_date) VALUES (?, ?, ?)",
            ("Jordan", "Self", None)
        )
        member_id = cur.lastrowid
    else:
        member_id = row[0]

    cur.execute(
        "SELECT account_id FROM Accounts WHERE member_id = ? AND institution = ?",
        (member_id, "Maplebrook Credit Union")
    )
    if cur.fetchone() is None:
        cur.executemany(
            "INSERT INTO Accounts (member_id, institution, account_type) VALUES (?, ?, ?)",
            [(member_id, "Maplebrook Credit Union", "Checking"),
             (member_id, "Maplebrook Credit Union", "Savings"),
             (member_id, "Maplebrook Credit Union", "Credit Card")]
        )
        print("Seeded Jordan with 3 demo accounts: Checking, Savings, Credit Card.")

    cur.execute(
        "SELECT account_id FROM Accounts WHERE member_id = ? AND institution = ?",
        (member_id, "Northwind Invest (Fabrikam Clearing)")
    )
    if cur.fetchone() is None:
        cur.execute(
            "INSERT INTO Accounts (member_id, institution, account_type) VALUES (?, ?, ?)",
            (member_id, "Northwind Invest (Fabrikam Clearing)", "Investment Portfolio")
        )
        print("Seeded Jordan's Northwind investment portfolio account.")

    cur.execute("SELECT COUNT(*) FROM Categories")
    if cur.fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO Categories (category_name, category_group) VALUES (?, ?)",
            [("Groceries", "Living"), ("Dining", "Living"), ("Subscriptions", "Living"),
             ("Auto & Fuel", "Living"), ("Income", "Income"), ("Transfer", "Other")]
        )


def main():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON;")
    create_schema(conn)
    seed_demo_accounts(conn)
    conn.commit()
    conn.close()
    print(f"Database ready at {DB_PATH}")


if __name__ == "__main__":
    main()
