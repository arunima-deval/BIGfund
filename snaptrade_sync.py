#!/usr/bin/env python3
"""Pull the fund's Fidelity positions through SnapTrade (read-only).

One-time setup (on your laptop):
    pip install snaptrade-python-sdk
    export SNAPTRADE_CLIENT_ID=...  SNAPTRADE_CONSUMER_KEY=...
    python3 snaptrade_sync.py connect
        -> registers a SnapTrade user, saves its id/secret to .env, and prints a link.
           Open the link and log in to Fidelity there (SnapTrade's page, not ours).

Every update (laptop or GitHub Actions):
    python3 snaptrade_sync.py export      # writes positions.json
    python3 build.py positions.json

Credentials come from environment variables (or .env next to this file):
    SNAPTRADE_CLIENT_ID, SNAPTRADE_CONSUMER_KEY
    SNAPTRADE_KEY_TYPE = "personal" (Client ID starts with PERS-) or "commercial"
    SNAPTRADE_USER_ID, SNAPTRADE_USER_SECRET  (commercial keys only)

positions.json contains no account numbers - accounts are labelled by build.py's
ACCOUNT_LABELS (matched on the last 4 digits) or "Account ####".
"""
import json
import os
import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENV_FILE = HERE / ".env"
sys.path.insert(0, str(HERE))
from build import ACCOUNT_LABELS, FUND_ACCOUNTS  # noqa: E402


def load_env():
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


def need(name):
    v = os.environ.get(name)
    if not v:
        sys.exit(f"Missing {name}. Set it as an environment variable or in {ENV_FILE.name}.")
    return v


def client():
    from snaptrade_client import SnapTrade, SnapTradeAuth
    key_type = os.environ.get("SNAPTRADE_KEY_TYPE", "commercial")
    make = SnapTradeAuth.personal_api_key if key_type == "personal" else SnapTradeAuth.commercial_api_key
    return SnapTrade(auth=make(consumer_key=need("SNAPTRADE_CONSUMER_KEY"),
                               client_id=need("SNAPTRADE_CLIENT_ID")))


def personal():
    return os.environ.get("SNAPTRADE_KEY_TYPE", "commercial") == "personal"


def user_args():
    """Personal keys are tied to one SnapTrade user, so no user id/secret is sent."""
    if personal():
        return {}
    return {"user_id": need("SNAPTRADE_USER_ID"), "user_secret": need("SNAPTRADE_USER_SECRET")}


def body(resp):
    return resp.body if hasattr(resp, "body") else resp


def connect():
    st = client()
    uid, secret = os.environ.get("SNAPTRADE_USER_ID"), os.environ.get("SNAPTRADE_USER_SECRET")
    if personal():
        pass  # personal keys skip user registration
    elif not (uid and secret):
        uid = uid or "big-fund"
        secret = body(st.authentication.register_snap_trade_user(user_id=uid))["userSecret"]
        with ENV_FILE.open("a") as f:
            f.write(f"SNAPTRADE_USER_ID={uid}\nSNAPTRADE_USER_SECRET={secret}\n")
        os.chmod(ENV_FILE, 0o600)
        print(f"Registered SnapTrade user '{uid}' and saved its secret to {ENV_FILE.name}.")
    link = body(st.authentication.login_snap_trade_user(
        broker="FIDELITY", connection_type="read", **user_args()))
    url = link.get("redirectURI") if isinstance(link, dict) else link
    print("\nOpen this link and sign in to Fidelity (read-only connection):\n")
    print(url)
    print("\nThen run:  python3 snaptrade_sync.py export")


def f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def export(out="positions.json"):
    st = client()
    ua = user_args()
    accounts = body(st.account_information.list_all_user_accounts(**ua))
    accounts = accounts.get("results", accounts) if isinstance(accounts, dict) else accounts
    if not accounts:
        sys.exit("No accounts connected yet - run `python3 snaptrade_sync.py connect` first.")
    accounts = [a for a in accounts if str(a.get("id"))[-4:] in FUND_ACCOUNTS]
    if not accounts:
        sys.exit(f"None of the connected accounts match FUND_ACCOUNTS {sorted(FUND_ACCOUNTS)} in build.py.")

    positions, cash = {}, {}
    for a in accounts:
        number = str(a.get("number") or a.get("account_number") or a.get("id"))
        label = ACCOUNT_LABELS.get(number[-4:], f"Account {number[-4:]}")
        res = body(st.account_information.get_all_account_positions(
            account_id=a["id"], **ua))
        for p in res.get("results", []):
            ins = p.get("instrument", {})
            units, price = f(p.get("units")), f(p.get("price"))
            if ins.get("kind") == "cash":
                cash[label] = cash.get(label, 0.0) + (units or 0.0) * (price or 1.0)
                continue
            if units is None or price is None:
                continue
            if p.get("cash_equivalent"):  # core money market (SPAXX) counts as cash
                cash[label] = cash.get(label, 0.0) + units * price
                continue
            sym = ins.get("raw_symbol") or ins.get("symbol")
            # the same ticker in two accounts is merged into one holding
            cur = positions.setdefault(sym, {"symbol": sym, "kind": ins.get("kind"),
                                             "description": ins.get("description"),
                                             "units": 0.0, "price": price, "costTotal": 0.0,
                                             "hasCost": True})
            avg = f(p.get("cost_basis"))
            cur["units"] += units
            if avg is None:
                cur["hasCost"] = False
            else:
                cur["costTotal"] += avg * units

    out_rows = []
    for p in positions.values():
        avg = p["costTotal"] / p["units"] if p["hasCost"] and p["units"] else None
        out_rows.append({"symbol": p["symbol"], "kind": p["kind"], "description": p["description"],
                         "units": p["units"], "price": p["price"], "avgCost": avg})

    trades, flows, balances = [], {}, {}
    for a in accounts:
        for t in all_transactions(st, a["id"], ua):
            d, typ, amt = (t.get("date") or "")[:10], t.get("type"), f(t.get("amount")) or 0.0
            desc = t.get("description") or ""
            if typ in ("CONTRIBUTION", "WITHDRAWAL", "JOURNALED"):
                # internal cash<->margin journals cancel out within the day; what's left is real money in/out
                flows[d] = flows.get(d, 0.0) + amt
            ins = t.get("instrument") or {}
            sym = ins.get("raw_symbol") or ins.get("symbol")
            if typ in ("BUY", "SELL") and sym and ins.get("kind") != "mutualfund":
                trades.append({"date": d, "type": typ, "symbol": sym, "kind": ins.get("kind"),
                               "units": abs(f(t.get("units")) or 0.0), "amount": abs(amt),
                               "book": "short" if "(Short)" in desc else "long",
                               "name": desc_name(desc, sym)})
        try:
            hist = body(st.account_information.get_account_balance_history(account_id=a["id"], **ua))
            for h in hist.get("history", []):
                v = f(h.get("total_value"))
                if v is not None:
                    d = str(h.get("date"))[:10]
                    balances[d] = balances.get(d, 0.0) + v
        except Exception as e:  # noqa: BLE001
            print(f"  ! no balance history for one account: {str(e)[:120]}")

    data = {"asOf": date.today().isoformat(), "cash": cash, "positions": out_rows,
            "trades": sorted(trades, key=lambda t: t["date"]),
            "flows": {d: round(v, 2) for d, v in sorted(flows.items()) if abs(v) > 0.5},
            "balances": {d: round(v, 2) for d, v in sorted(balances.items())}}
    (HERE / out).write_text(json.dumps(data, indent=2))
    print(f"Wrote {out}: {len(out_rows)} positions, cash {sum(cash.values()):,.2f}, "
          f"{len(trades)} trades, {len(balances)} days of balances, {len(data['flows'])} deposit/withdrawal days")


def all_transactions(st, account_id, ua):
    from datetime import date as _d
    rows, off = [], 0
    while True:
        t = body(st.account_information.get_account_transactions(
            account_id=account_id, start_date=_d(2000, 1, 1), offset=off, limit=1000, **ua))
        page = t.get("data", [])
        rows += page
        off += len(page)
        if not page or off >= t.get("pagination", {}).get("total", 0):
            return rows


def desc_name(desc, sym):
    """'YOU SOLD SHORT SALE NEBIUS GROUP N V COM ... (NBIS) (Short)' -> 'NEBIUS GROUP N V COM ...'"""
    import re
    s = re.sub(r"^YOU (BOUGHT|SOLD)( SHORT COVER| SHORT SALE)?\s*", "", desc)
    s = s.split(f"({sym})")[0].split(" - ")[0]
    return s.strip()


if __name__ == "__main__":
    load_env()
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "connect":
        connect()
    elif cmd == "export":
        export()
    else:
        sys.exit(__doc__)
