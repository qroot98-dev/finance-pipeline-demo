"""
run_demo.py

Runs the whole pipeline on the fictional data in sample_data/, start to
finish. No SimpleFIN or Google login, and no internet connection, is needed.

    pip install -r requirements.txt
    python run_demo.py

It works in its own demo_output/ folder, with its own database, and starts
fresh each time. The finished report is in demo_output/report/, one CSV file
per tab that would otherwise go to the Google Sheet.
"""

import shutil
import subprocess
import sys
from pathlib import Path

from make_sample_data import AS_OF, SAMPLE_DIR

HERE = Path(__file__).resolve().parent

STEPS = [
    ["setup_database.py"],
    ["import_transactions.py"],
    ["import_simplefin.py", "--sample", "simplefin.json", "--apply"],
    ["import_holdings.py"],
    ["categorize_transactions.py"],
    ["check_data.py"],
    ["show_uncategorized.py"],
    ["push_to_sheets.py", "--local", "report", "--as-of", AS_OF],
]


def run(work_dir):
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    (work_dir / "family_finance.db").unlink(missing_ok=True)
    shutil.copytree(SAMPLE_DIR, work_dir, dirs_exist_ok=True)
    for step in STEPS:
        print(f"\n##### {' '.join(step)}", flush=True)
        subprocess.run([sys.executable, str(HERE / step[0]), *step[1:]], cwd=work_dir, check=True)
    return work_dir / "report"


if __name__ == "__main__":
    print(f"\nDone. Open the report in {run(HERE / 'demo_output')}")
