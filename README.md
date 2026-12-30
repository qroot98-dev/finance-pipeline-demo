# Finance pipeline demo

A Python pipeline that gathers bank exports, a bank feed and investment statements into one SQLite database, then writes a monthly report. It was built with AI-assisted coding.

**All data here is fictional.** Every person, bank, shop and amount in `sample_data/` is invented.

## Run it

You need Python 3.10 or newer. No bank or Google login is needed.

```
pip install -r requirements.txt
python run_demo.py
```

The report appears in `demo_output/report/`, one CSV file per tab.

## What it does

| Step | Script |
|---|---|
| Create the database | `setup_database.py` |
| Load bank CSV exports, skipping rows already loaded | `import_transactions.py` |
| Load the SimpleFIN bank feed, skipping dates the CSVs cover | `import_simplefin.py` |
| Read holdings from statement PDFs | `import_holdings.py` |
| Sort transactions into categories by merchant | `categorize_transactions.py` |
| List possible duplicates and uncategorized rows | `check_data.py`, `show_uncategorized.py` |
| Pair transfers, total each month and write the report | `push_to_sheets.py` |

`simplefin_connect.py` and `simplefin_preview.py` are only needed with a real SimpleFIN account. The report can also go to a Google Sheet; the setup is described at the top of `push_to_sheets.py`.

## Test it

```
python -m unittest -v
```

The tests cover duplicate imports, transfers and monthly totals.

## If you use your own data

Work in a separate private copy. The `.gitignore` leaves out databases, Google key files, and any CSV or PDF in the main folder, but check what you are committing.
