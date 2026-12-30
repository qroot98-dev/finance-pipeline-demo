"""
make_sample_data.py

Writes the fictional data in sample_data/. Every person, bank, merchant and
amount is invented. The files are already included, so you only need to run
this after changing the sample data below.

  - Maplebrook CSV exports: checking, savings, Visa (July and August 2026),
    plus a second checking export that overlaps the first on purpose.
  - simplefin.json: what SimpleFIN would return for all accounts, July to
    September. It overlaps the CSVs on purpose too.
  - Northwind Statements/: three statement PDFs, two in the older layout and
    one in the newer layout.

Run:  python make_sample_data.py
"""

import csv
import json
from datetime import date, datetime, timezone
from pathlib import Path

SAMPLE_DIR = Path(__file__).resolve().parent / "sample_data"
AS_OF = "2026-09-30"
MONTHS = (7, 8, 9)
GROCERIES = {7: -86.40, 8: -92.15, 9: -78.30}


def d(month, day):
    return date(2026, month, day)


def build_ledger():
    """{account: [(date, bank's transaction type, memo, amount), ...]}"""
    checking, savings, visa, card, cloudmere, brokerage = [], [], [], [], [], []
    for m in MONTHS:
        month_end = 30 if m == 9 else 31
        checking += [
            (d(m, 1), "Direct Deposit", "EXAMPLECO PAYROLL", 2100.00),
            (d(m, 5), "Point of Sale", "GREENBASKET #12", GROCERIES[m]),
            (d(m, 10), "Online Transfer", "TO SAVINGS", -300.00),
            (d(m, 15), "Direct Deposit", "EXAMPLECO PAYROLL", 2100.00),
            (d(m, 18), "ACH Withdrawal", "SAMPLECARD EPAYMENT", -110.00),
            (d(m, 20), "Online Payment", "MAPLEBROOK VISA", -120.00),
            (d(m, 22), "ACH Withdrawal", "HARBORLIGHT BROKERAGE", -250.00),
        ]
        savings += [
            (d(m, 11), "Online Transfer", "FROM CHECKING", 300.00),
            (d(m, month_end), "Interest", "INTEREST PAID", 4.10),
        ]
        visa += [
            (d(m, 6), "Purchase", "QUIKFUEL 204", -45.00),
            (d(m, 14), "Purchase", "COPPER KETTLE", -28.50),
            (d(m, 20), "Online Payment", "THANK YOU", 120.00),
        ]
        card += [
            (d(m, 4), "", "STREAMLY MONTHLY", -15.99),
            (d(m, 9), "", "EVERYSHOP ORDER", -64.20),
            (d(m, 16), "", "NOODLE HARBOR", -32.75),
            (d(m, 19), "", "PAYMENT RECEIVED - THANK YOU", 110.00),
        ]
        cloudmere.append((d(m, 28), "", "INTEREST PAID", 6.25))
        brokerage.append((d(m, 23), "", "FUNDS RECEIVED", 250.00))

    # Rent is 1,400, split evenly with roommate Casey. In July Casey paid the
    # landlord and Jordan sent Casey half; from August Jordan pays the landlord
    # and Casey sends half. Jordan's real cost is 700 every month.
    checking += [
        (d(7, 1), "Withdrawal", "PAYMENT TO CASEY MORGAN", -700.00),
        (d(8, 1), "ACH Withdrawal", "RENTWELL PROPERTY MGMT", -1400.00),
        (d(8, 2), "Deposit", "PAYMENT FROM CASEY MORGAN", 700.00),
        (d(9, 1), "ACH Withdrawal", "RENTWELL PROPERTY MGMT", -1400.00),
        (d(9, 2), "Deposit", "PAYMENT FROM CASEY MORGAN", 700.00),
    ]

    # one-offs
    checking += [
        (d(7, 12), "Withdrawal", "JORDAN RIVERS OTHER BANK", -150.00),
        (d(8, 25), "Service Charge", "MONTHLY SERVICE FEE", -5.00),
        (d(9, 12), "Deposit", "JORDAN RIVERS OTHER BANK", 75.00),
    ]
    card += [
        (d(8, 21), "", "EVERYSHOP REFUND", 20.00),
        (d(9, 24), "", "MYSTERY KIOSK 88", -9.00),   # matches no category on purpose
    ]
    accounts = {"checking": checking, "savings": savings, "visa": visa,
                "card": card, "cloudmere": cloudmere, "brokerage": brokerage}
    return {name: sorted(rows, key=lambda r: r[0]) for name, rows in accounts.items()}


# ---------- bank CSV exports ----------

def write_csv(path, account_name, prefix, rows, first, last):
    # Number the whole ledger first, so a transaction keeps the same number in
    # every export it appears in -- as it would at a real bank.
    numbered = [(f"{prefix}-{i:04d}", *row) for i, row in enumerate(rows, 1)]
    with open(path, "w", newline="", encoding="utf-8") as f:
        f.write(f"Account Name : {account_name}\nAccount Number : SAMPLE\n"
                f"Date Range : {first:%m/%d/%Y}-{last:%m/%d/%Y}\n")
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["Transaction Number", "Date", "Description", "Memo", "Amount Debit", "Amount Credit"])
        for number, day, kind, memo, amount in numbered:
            if first <= day <= last:
                debit, credit = (f"{amount:.2f}", "") if amount < 0 else ("", f"{amount:.2f}")
                w.writerow([number, f"{day:%m/%d/%Y}", kind, memo, debit, credit])
        w.writerow(["", f"{last:%m/%d/%Y}", "Comment", "Sample note with no amount", "", ""])


# ---------- SimpleFIN ----------

def epoch(day):
    return int(datetime(day.year, day.month, day.day, 12, tzinfo=timezone.utc).timestamp())


def simplefin_account(sf_id, org, name, balance, rows=()):
    return {
        "id": sf_id, "org": {"name": f"{org} Jordan"}, "name": name, "currency": "USD",
        "balance": f"{balance:.2f}", "balance-date": epoch(date.fromisoformat(AS_OF)),
        "transactions": [
            {"id": f"{sf_id}-{i:04d}", "posted": epoch(day), "amount": f"{amount:.2f}",
             "description": f"{kind} {memo}".strip()}
            for i, (day, kind, memo, amount) in enumerate(rows, 1)
        ],
    }


def write_simplefin(path, ledger):
    bank = "Maplebrook Credit Union"
    card = simplefin_account("demo-card", "Samplecard", "Everyday Card (0004)", -121.94, ledger["card"])
    card["transactions"].append({"id": "demo-card-pending", "posted": 0, "pending": True,
                                 "amount": "-12.00", "description": "BLUE FINCH CAFE"})
    data = {"as-of": AS_OF, "accounts": [
        simplefin_account("demo-checking", bank, "Free Checking (0001)", 5120.15, ledger["checking"]),
        simplefin_account("demo-savings", bank, "Savings (0002)", 3912.30, ledger["savings"]),
        simplefin_account("demo-visa", bank, "Visa (0003)", -73.50, ledger["visa"]),
        simplefin_account("demo-mm", bank, "Money Market (0009)", 0.00),
        card,
        simplefin_account("demo-cloudmere", "Cloudmere Bank", "Online Savings (0005)", 2518.75, ledger["cloudmere"]),
        simplefin_account("demo-brokerage", "Harborlight Brokerage", "Individual (0006)", 4750.00, ledger["brokerage"]),
        simplefin_account("demo-pixel", "Pixelvest", "Investing (0007)", 640.00),
        simplefin_account("demo-crypto", "Pixelvest", "Crypto (0008)", 210.00),
    ]}
    path.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")


# ---------- statement PDFs ----------

def write_pdf(path, lines):
    """A minimal one-page text PDF, so no PDF-writing package is needed."""
    def esc(text):
        return text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")

    text = "BT /F1 9 Tf 14 TL 40 750 Td " + " ".join(f"({esc(ln)}) Tj T*" for ln in lines) + " ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(text)} >>\nstream\n{text}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{obj}\nendobj\n".encode("ascii")
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii")
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode("ascii")
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii")
    path.write_bytes(out)


def write_statements(folder):
    folder.mkdir(exist_ok=True)
    old_layout = [
        ("2026-07.pdf", "July 1, 2026 - July 31, 2026", "100.00", "1,000.00", "1,500.00"),
        ("2026-08.pdf", "August 1, 2026 - August 31, 2026", "104.00", "1,040.00", "1,540.00"),
    ]
    for filename, period, price, value, total in old_layout:
        write_pdf(folder / filename, [
            "NORTHWIND INVEST - FICTIONAL SAMPLE STATEMENT", period,
            f"SAMPLE BROAD MARKET FUND SBMF C 10 ${price} ${value}",
            "EXAMPLE BOND FUND EXBF C 8 $50.00 $400.00",
            "SAMPLE CASH SWEEP PROGRAM CASHX C 100 $1.00 $100.00",
            f"TOTAL PRICED PORTFOLIO $1,500.00 ${total}",
        ])
    write_pdf(folder / "2026-09.pdf", [
        "NORTHWIND INVEST - FICTIONAL SAMPLE STATEMENT",
        "Statement Date: 2026-09-01 - 2026-09-30",
        "Total FDIC Insured Bank Deposits $100.00",
        "Total Net Worth $1,540.00 $1,580.00",
        "PORTFOLIO",
        "Description Symbol Quantity Loan Price Market Value Cost Gain Pct",
        "SAMPLE BROAD MARKET FUND SBMF 10 0 108.00 1,080.00 950.00 130.00 13.68",
        "EXAMPLE BOND FUND EXBF 8 0 50.00 400.00 400.00 0.00 0.00",
        "TRADING ACTIVITIES",
    ])


def main():
    SAMPLE_DIR.mkdir(exist_ok=True)
    ledger = build_ledger()
    start, end = d(7, 1), d(8, 31)
    write_csv(SAMPLE_DIR / "checking.csv", "Free Checking", "CK", ledger["checking"], start, end)
    write_csv(SAMPLE_DIR / "checking_overlap.csv", "Free Checking", "CK", ledger["checking"], d(8, 15), end)
    write_csv(SAMPLE_DIR / "savings.csv", "Savings", "SV", ledger["savings"], start, end)
    write_csv(SAMPLE_DIR / "visa.csv", "Visa", "VS", ledger["visa"], start, end)
    write_simplefin(SAMPLE_DIR / "simplefin.json", ledger)
    write_statements(SAMPLE_DIR / "Northwind Statements")
    print(f"Sample data written to {SAMPLE_DIR}")


if __name__ == "__main__":
    main()
