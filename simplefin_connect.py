"""
simplefin_connect.py

One-time setup + connection check for SimpleFIN.

First run:  asks for your SimpleFIN setup token (typed here, on your own
            computer), trades it for a long-lived access URL, and saves
            that URL to a file in your user folder -- deliberately OUTSIDE
            this project folder, so it isn't synced anywhere.
Every run:  asks SimpleFIN for a balances-only list of the accounts you've
            linked and prints them. No transactions are pulled and nothing
            is written to the database -- this is just "can we see them?"

The access URL has a username and password embedded in it. It is read-only,
but it still lets anyone who has it read your financial data -- treat it
like a password and don't paste it into chats or documents.

If claiming fails, generate a fresh setup token in SimpleFIN (they are
one-time use) and run this again.
"""

import base64
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ACCESS_FILE = Path.home() / ".simplefin" / "access_url.txt"
HEADERS = {"User-Agent": "FinancePipelineDemo/1.0"}


def claim_access_url(setup_token):
    token = setup_token.strip()
    token += "=" * (-len(token) % 4)  # tolerate missing base64 padding
    claim_url = base64.b64decode(token).decode("utf-8").strip()
    req = urllib.request.Request(claim_url, data=b"", method="POST", headers=HEADERS)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8").strip()


def api_get(access_url, path, params=None):
    parts = urllib.parse.urlsplit(access_url)
    host = parts.hostname + (f":{parts.port}" if parts.port else "")
    url = f"{parts.scheme}://{host}{parts.path}".rstrip("/") + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    creds = f"{urllib.parse.unquote(parts.username)}:{urllib.parse.unquote(parts.password)}"
    auth = base64.b64encode(creds.encode("utf-8")).decode("ascii")
    req = urllib.request.Request(url, headers={**HEADERS, "Authorization": f"Basic {auth}"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.load(resp)


def load_sample(path):
    """Stand-in for SimpleFIN: serve accounts from a local JSON file, no login.

    Returns (fetch, now). fetch takes the same arguments as api_get and applies
    the same start/end date filter; now is the file's own "as-of" time, so the
    demo gives the same result on any day."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    as_of = datetime.fromisoformat(data["as-of"]).replace(tzinfo=timezone.utc)

    def fetch(_access_url, _path, params=None):
        params = params or {}
        start, end = params.get("start-date", 0), params.get("end-date", float("inf"))
        accounts = [
            {**acct, "transactions": [t for t in acct.get("transactions", [])
                                      if t.get("pending") or start <= t["posted"] < end]}
            for acct in data["accounts"]
        ]
        return {"errors": [], "accounts": accounts}

    return fetch, int(as_of.timestamp())


def get_access_url():
    if ACCESS_FILE.exists():
        print(f"Using saved connection from {ACCESS_FILE}")
        return ACCESS_FILE.read_text().strip()

    print("No saved SimpleFIN connection yet.")
    setup_token = input("Paste your SimpleFIN setup token here and press Enter: ")
    try:
        access_url = claim_access_url(setup_token)
    except ValueError:
        raise SystemExit("That doesn't look like a setup token (it should be one long "
                         "string of letters and numbers). Copy it again from SimpleFIN.")
    ACCESS_FILE.parent.mkdir(parents=True, exist_ok=True)
    ACCESS_FILE.write_text(access_url)
    print(f"Step 1 OK: token accepted. Access URL saved to {ACCESS_FILE}")
    return access_url


def explain_http_error(step, e):
    try:
        body = e.read().decode("utf-8", errors="replace").strip()[:300]
    except Exception:
        body = ""
    print(f"\nFailed at: {step}")
    print(f"SimpleFIN returned HTTP {e.code} {e.reason}")
    if body:
        print(f"Message from server: {body}")


def main():
    try:
        access_url = get_access_url()
    except urllib.error.HTTPError as e:
        explain_http_error("step 1 (trading the setup token for an access URL)", e)
        print("\nNothing was saved. Setup tokens work only once, so generate a fresh")
        print("one in SimpleFIN and run this again.")
        return

    try:
        data = api_get(access_url, "/accounts", {"balances-only": 1})
    except urllib.error.HTTPError as e:
        explain_http_error("step 2 (listing your accounts)", e)
        print("\nThe token was accepted earlier, so the saved connection is the suspect.")
        print(f"Delete {ACCESS_FILE}, generate a fresh token in SimpleFIN, and run again.")
        return

    for message in data.get("errors", []):
        print(f"SimpleFIN notice: {message}")

    accounts = data.get("accounts", [])
    print(f"\nSimpleFIN can see {len(accounts)} account(s):\n")
    for acct in accounts:
        org = acct.get("org", {})
        print(f"  Institution: {org.get('name') or org.get('domain')}")
        print(f"  Account:     {acct.get('name')}")
        print(f"  Balance:     {acct.get('balance')} {acct.get('currency', '')}")
        print()


if __name__ == "__main__":
    main()
