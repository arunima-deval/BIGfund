#!/usr/bin/env python3
"""Build the BIG returns dashboard.

Usage:
    python3 build.py ~/Downloads/Portfolio_Positions_Nov-30-2026.csv   # Fidelity CSV export
    python3 build.py positions.json                                    # from snaptrade_sync.py

Writes:
    dashboard.html   -> paste the whole file into a Squarespace Code Block
    preview.html     -> same thing wrapped in a full page, for checking locally
    docs/data.json   -> the data the snippet loads live when DATA_URL is set (GitHub Pages)
    docs/index.html  -> standalone page (GitHub Pages)

Account numbers, CUSIPs and anything not shown on the page are dropped here,
so they never end up in the public site's source.
"""
import base64
import csv
import json
import math
import os
import re
import statistics
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent

# ---------------------------------------------------------------- settings --

# Public names for each account, keyed by the last 4 digits of the account number.
# Fidelity CSV account numbers and SnapTrade account ids both match on their last 4 characters.
ACCOUNT_LABELS = {"0557": "Active portfolio", "9943": "Index sleeve",
                  "f032": "Active portfolio", "d5d8": "Index sleeve"}

# Only these accounts count as "the fund" (last 4 of the Fidelity number / SnapTrade id).
# The index sleeve (VOO + money market) is left out.
FUND_ACCOUNTS = {"0557", "f032"}

# Fidelity sometimes shows internal IDs instead of tickers: id -> (ticker, name, sector)
SYMBOL_OVERRIDES = {"ZZCWAH5S8": ("MICC", "Magnum Ice Cream Co", "Consumer staples")}

# Friendlier names than the brokerage's all-caps descriptions.
NAME_OVERRIDES = {
    "AEHR": "Aehr Test Systems", "ANAB": "AnaptysBio", "AVGO": "Broadcom",
    "CLS": "Celestica", "GPGI": "GPGI Inc.", "GT": "Goodyear Tire & Rubber",
    "HOOD": "Robinhood Markets", "ISRG": "Intuitive Surgical", "MSFT": "Microsoft",
    "NVDA": "NVIDIA", "UNLYF": "Unilever", "VOO": "Vanguard S&P 500 ETF",
    "MICC": "Magnum Ice Cream Co",
}

# Sector calls that beat the brokerage's classification (edit freely).
SECTOR_OVERRIDES = {
    "AEHR": "Industrials", "GPGI": "Industrials", "GT": "Industrials",
    "SKX": "Consumer discretionary", "VOO": "Index fund", "SPY": "Index fund",
}

# Each sector is compared with its SPDR sector ETF instead of the whole S&P 500.
SECTOR_ETFS = {
    "Information technology": "XLK", "Health care": "XLV", "Industrials": "XLI",
    "Financials": "XLF", "Consumer staples": "XLP", "Consumer discretionary": "XLY",
    "Communication services": "XLC", "Energy": "XLE", "Materials": "XLB",
    "Real estate": "XLRE", "Utilities": "XLU",
}

BENCHMARK = "SPY"          # S&P 500 proxy (total return via adjusted closes)
HISTORY_RANGE = "5y"       # how far back the backtest goes
RISK_FREE_DEFAULT = 0.036  # used for Sharpe when the CSV's money-market yield isn't available

# Where the Squarespace snippet should load live data from (leave "" to use the
# data baked into dashboard.html). Example: "https://<you>.github.io/big-dashboard/data.json"
DATA_URL = os.environ.get("BIG_DATA_URL", "https://arunima-deval.github.io/BIGfund/data.json")

SECTORS_FILE = HERE / "sectors.json"   # ticker -> sector, remembered from CSV builds
PITCHES_FILE = HERE / "pitches.json"   # ticker -> {pitched, memo, side}; fill this in by hand
LOGO_DIR = HERE / "logos"              # cached logo PNGs

UA = {"User-Agent": "Mozilla/5.0"}

# ----------------------------------------------------------------- helpers --


def num(s):
    """'$1,234.56' / '+3.2%' / '--' -> float or None."""
    s = (str(s) if s is not None else "").strip().replace("$", "").replace(",", "").replace("%", "")
    if s in ("", "--"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def http_get(url, timeout=20):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


# ------------------------------------------------------------ data sources --


def load_fidelity_csv(path):
    rows = list(csv.reader(open(path, encoding="utf-8-sig")))
    col = {}
    for i, h in enumerate(rows[0]):
        col.setdefault(h.strip(), i)  # Fidelity duplicates some columns; first wins

    def g(r, name):
        i = col[name]
        return r[i] if i < len(r) else ""

    holdings, cash, rf = [], {}, None
    for r in rows[1:]:
        if len(r) < 10 or not r[0].strip():
            continue  # disclaimer / blank lines
        acct = r[0].strip()
        if acct[-4:] not in FUND_ACCOUNTS:
            continue
        label = ACCOUNT_LABELS.get(acct[-4:], f"Account {acct[-4:]}")
        sym = g(r, "Symbol").strip().rstrip("*")
        value = num(g(r, "Current value")) or 0.0
        if g(r, "Security type").strip() == "Core":
            cash[label] = cash.get(label, 0.0) + value
            y = num(g(r, "SEC yield"))
            if y:
                rf = y / 100
            continue
        name = NAME_OVERRIDES.get(sym, g(r, "Description").strip().title())
        sector = SECTOR_OVERRIDES.get(sym) or g(r, "Sector").strip()
        if sym in SYMBOL_OVERRIDES:
            sym, name, sector = SYMBOL_OVERRIDES[sym]
        if g(r, "Security type").strip() == "Exchange Traded":
            sector = "Index fund"
        holdings.append({
            "symbol": sym, "name": name,
            "sector": sector if sector and sector != "--" else "Other",
            "qty": num(g(r, "Quantity")), "avgCost": num(g(r, "Average cost basis")),
            "price": num(g(r, "Last price")), "value": value,
            "cost": num(g(r, "Cost basis total")),
            "dayGain": num(g(r, "Today's gain/loss $")) or 0.0,
        })

    asof = None
    for r in rows:
        m = r and re.search(r"Date downloaded (\w{3}-\d{2}-\d{4})", r[0])
        if m:
            asof = datetime.strptime(m.group(1), "%b-%d-%Y").date()
    if not asof:
        m = re.search(r"(\w{3}-\d{2}-\d{4})", Path(path).name)
        asof = datetime.strptime(m.group(1), "%b-%d-%Y").date() if m else date.today()

    # remember sectors so SnapTrade builds (which don't include sector) can reuse them
    known = load_json(SECTORS_FILE, {})
    known.update({h["symbol"]: h["sector"] for h in holdings if h["sector"] != "Other"})
    SECTORS_FILE.write_text(json.dumps(known, indent=2, sort_keys=True) + "\n")

    return {"asOf": asof, "cash": cash, "holdings": holdings, "rf": rf}


def load_positions_json(path):
    """positions.json written by snaptrade_sync.py export."""
    raw = load_json(path, None)
    if raw is None:
        sys.exit(f"Couldn't read {path}")
    sectors = load_json(SECTORS_FILE, {})
    holdings = []
    for p in raw["positions"]:
        sym = p["symbol"]
        if sym in SYMBOL_OVERRIDES:
            sym, name, sector = SYMBOL_OVERRIDES[sym]
        else:
            name = NAME_OVERRIDES.get(sym, (p.get("description") or sym).title())
            sector = SECTOR_OVERRIDES.get(sym) or ("Index fund" if p.get("kind") == "etf" else sectors.get(sym, "Other"))
        qty, price, avg = p["units"], p["price"], p.get("avgCost")
        holdings.append({
            "symbol": sym, "name": name, "sector": sector, "qty": qty, "avgCost": avg,
            "price": price, "value": qty * price,
            "cost": qty * avg if avg is not None else None,
            "dayGain": None,  # filled from market data below
        })
    return {"asOf": date.fromisoformat(raw["asOf"]), "cash": raw["cash"],
            "holdings": holdings, "rf": None, "live": True,
            "trades": raw.get("trades", []), "flows": raw.get("flows", {}),
            "balances": raw.get("balances", {})}


# ------------------------------------------------------------- market data --


def fetch_market(symbol):
    """Yahoo Finance daily bars -> {'adj': {date: px}, 'close': {date: px}, 'exchange': str}."""
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
           f"?range={HISTORY_RANGE}&interval=1d&events=div,split")
    res = json.loads(http_get(url))["chart"]["result"][0]
    ts = res.get("timestamp") or []
    adj = res["indicators"]["adjclose"][0]["adjclose"]
    close = res["indicators"]["quote"][0]["close"]
    out = {"adj": {}, "close": {}, "exchange": exchange_label(res.get("meta", {}))}
    for t, a, c in zip(ts, adj, close):
        d = datetime.fromtimestamp(t, timezone.utc).date()
        if a is not None:
            out["adj"][d] = a
        if c is not None:
            out["close"][d] = c
    # today's bar is often empty in the daily series; the quote's current price fills it in
    meta = res.get("meta", {})
    px, t = meta.get("regularMarketPrice"), meta.get("regularMarketTime")
    if px and t:
        d = datetime.fromtimestamp(t, timezone.utc).date()
        if d not in out["close"] and (not out["close"] or d > max(out["close"])):
            out["close"][d] = px
            out["adj"].setdefault(d, px)
    return out


def exchange_label(meta):
    full = (meta.get("fullExchangeName") or meta.get("exchangeName") or "").lower()
    if "nasdaq" in full:
        return "NASDAQ"
    if "arca" in full:
        return "NYSE Arca"
    if "american" in full or full == "ase":
        return "NYSE American"
    if "nyse" in full:
        return "NYSE"
    if "pink" in full or "otc" in full or full == "pnk":
        return "OTC"
    if "amsterdam" in full:
        return "Euronext"
    return meta.get("fullExchangeName") or ""


def logo_data_uri(symbol):
    """Logo PNG embedded as a data: URI (cached in logos/). None if unavailable."""
    LOGO_DIR.mkdir(exist_ok=True)
    f = LOGO_DIR / f"{symbol}.png"
    if not f.exists():
        try:
            b = http_get(f"https://financialmodelingprep.com/image-stock/{symbol}.png", timeout=10)
            if not b.startswith(b"\x89PNG"):
                return None
            f.write_bytes(b)
        except Exception:  # noqa: BLE001
            return None
    return "data:image/png;base64," + base64.b64encode(f.read_bytes()).decode()


def sharpe(prices, rf, short=False):
    """Annualized Sharpe from a list of daily prices (a short position earns the negated returns)."""
    rets = [(b / a - 1) * (-1 if short else 1) for a, b in zip(prices, prices[1:]) if a]
    if len(rets) < 20:
        return None
    ex = [r - rf / 252 for r in rets]
    sd = statistics.stdev(ex)
    return round(statistics.mean(ex) / sd * math.sqrt(252), 2) if sd else None


def enrich(holdings, market, pitches, rf, asof):
    """Per-holding exchange, logo, sparkline since pitch (or 1Y), Sharpe, and day change."""
    year_ago = asof - timedelta(days=365)
    for h in holdings:
        p = pitches.get(h["symbol"], {})
        h["side"] = p.get("side") or "Long"
        h["memo"] = p.get("memo") or None
        h["pitched"] = p.get("pitched") or None
        m = market.get(h["symbol"])
        h["exchange"] = m["exchange"] if m else ""
        h["logo"] = logo_data_uri(h["symbol"])
        if h["cost"] is not None:
            h["gain"] = h["value"] - h["cost"]
            h["gainPct"] = h["gain"] / h["cost"] * 100 if h["cost"] else 0.0
        if not m:
            h.update(spark=None, sharpe=None)
            continue
        start = date.fromisoformat(h["pitched"]) if h["pitched"] else year_ago
        days = sorted(d for d in m["close"] if d >= start)
        closes = [m["close"][d] for d in days]
        step = max(1, math.ceil(len(days) / 90))  # downsample to ~90 points, keep the last
        idx = list(range(0, len(days), step))
        if idx and idx[-1] != len(days) - 1:
            idx.append(len(days) - 1)
        h["spark"] = {"d": [days[i].isoformat() for i in idx],
                      "p": [round(closes[i], 4) for i in idx],
                      "from": "pitch" if h["pitched"] else "1y"} if days else None
        adj_days = sorted(d for d in m["adj"] if d >= start)
        h["sharpe"] = sharpe([m["adj"][d] for d in adj_days], rf)
        if h["dayGain"] is None:
            cl = [m["close"][d] for d in sorted(m["close"])[-2:]]
            h["dayGain"] = h["qty"] * (cl[-1] - cl[0]) if len(cl) == 2 else 0.0


def backtest(holdings, market):
    """Chain-link daily returns of today's share counts held unchanged (ex-cash),
    for the whole fund and for each sector, alongside the benchmark.
    A holding joins once it has a price history."""
    bench = market[BENCHMARK]["adj"]
    dates = sorted(bench)
    px, short = {}, []
    for h in holdings:
        m = market.get(h["symbol"])
        if not m or not m["adj"]:
            continue
        series, last = [], None
        for d in dates:
            last = m["adj"].get(d, last)  # forward-fill gaps (holidays, thin OTC days)
            series.append(last)
        px[h["symbol"]] = (h["qty"] or 0, series, h["sector"])
        first = min(m["adj"])
        if first > dates[0]:
            short.append({"symbol": h["symbol"], "since": first.isoformat()})

    def link(members):
        out, level = [100.0], 100.0
        for i in range(1, len(dates)):
            prev = cur = 0.0
            for qty, s, _ in members:
                if s[i - 1] is not None and s[i] is not None:
                    prev += qty * s[i - 1]
                    cur += qty * s[i]
            if prev:
                level *= cur / prev
            out.append(round(level, 3))
        return out

    sectors = {}
    for sec in sorted({v[2] for v in px.values()}):
        if sec == "Index fund":
            continue  # it *is* the S&P 500
        members = [v for v in px.values() if v[2] == sec]
        sectors[sec] = {"series": link(members),
                        "symbols": [k for k, v in px.items() if v[2] == sec]}
    b0 = bench[dates[0]]
    return {
        "benchmark": "S&P 500",
        "dates": [d.isoformat() for d in dates],
        "fund": link(list(px.values())),
        "bench": [round(bench[d] / b0 * 100, 3) for d in dates],
        "sectors": sectors,
        "short": short,
    }


def attach_sector_etfs(history, market):
    """Add each sector's ETF as its comparison line (falls back to the S&P 500)."""
    dates = [date.fromisoformat(d) for d in history["dates"]]
    for sec, v in history["sectors"].items():
        etf = SECTOR_ETFS.get(sec)
        if etf and etf not in market:
            try:
                market[etf] = fetch_market(etf)
            except Exception as e:  # noqa: BLE001
                print(f"  ! no market data for {etf}: {e}")
        m = market.get(etf) if etf else None
        if not m:
            v["etf"], v["bench"] = "S&P 500", history["bench"]
            continue
        series, last = [], None
        for d in dates:
            last = m["adj"].get(d, last)
            series.append(last)
        first = next((x for x in series if x), None)
        v["etf"] = etf
        v["bench"] = [round((x or first) / first * 100, 3) for x in series]


def load_closed(path=None):
    """closed_positions.csv: Symbol,Name,Sector,Side,Opened,Closed,Shares,Entry,Exit,Memo"""
    path = path or HERE / "closed_positions.csv"
    if not Path(path).exists():
        return []
    out = []
    for r in csv.DictReader(open(path, encoding="utf-8-sig")):
        r = {k.strip().lower(): (v or "").strip() for k, v in r.items() if k}
        if not r.get("symbol") or not r.get("entry") or not r.get("exit"):
            continue
        sym = r["symbol"].upper()
        side = r.get("side") or "Long"
        shares, entry, exit_ = num(r.get("shares")) or 0.0, num(r["entry"]), num(r["exit"])
        sign = -1 if side.lower() == "short" else 1
        out.append({
            "symbol": sym, "name": r.get("name") or NAME_OVERRIDES.get(sym, sym),
            "sector": r.get("sector") or load_json(SECTORS_FILE, {}).get(sym, "Other"),
            "side": side, "opened": r.get("opened") or None, "closedOn": r.get("closed") or None,
            "qty": shares, "avgCost": entry, "price": exit_,
            "gain": sign * shares * (exit_ - entry),
            "gainPct": sign * (exit_ / entry - 1) * 100 if entry else 0.0,
            "memo": r.get("memo") or None,
        })
    return out


def enrich_closed(closed, market, rf):
    for h in closed:
        m = market.get(h["symbol"])
        h["exchange"] = m["exchange"] if m else ""
        h["logo"] = logo_data_uri(h["symbol"])
        h["spark"], h["sharpe"] = None, None
        if not (m and h["opened"]):
            continue
        a = date.fromisoformat(h["opened"])
        b = date.fromisoformat(h["closedOn"]) if h["closedOn"] else max(m["close"])
        days = sorted(d for d in m["close"] if a <= d <= b)
        if len(days) > 1:
            step = max(1, math.ceil(len(days) / 90))
            idx = list(range(0, len(days), step))
            if idx[-1] != len(days) - 1:
                idx.append(len(days) - 1)
            h["spark"] = {"d": [days[i].isoformat() for i in idx],
                          "p": [round(m["close"][days[i]], 4) for i in idx], "from": "held"}
            h["sharpe"] = sharpe([m["adj"][d] for d in sorted(d for d in m["adj"] if a <= d <= b)], rf,
                                 short=str(h.get("side")).lower() == "short")


# --------------------------------------------- live history (SnapTrade only) --

# Fidelity sometimes trades under a CUSIP/internal id: id -> (ticker, units multiplier)
SYMBOL_ALIASES = {
    "G92087165": ("UNLYF", 40 / 46),   # pre-reverse-split Unilever (46 old -> 40 new shares)
    "830566105": ("SKX", 1.0),         # Skechers (taken private in 2025)
    "ZZCWAH5S8": ("MICC", 1.0),        # Magnum Ice Cream spin-off
}
NAME_OVERRIDES.setdefault("SKX", "Skechers")
NAMES_FILE = HERE / "names.json"
FUND_HISTORY_FILE = HERE / "docs" / "fund_history.json"  # grows each run beyond SnapTrade's 1-year window
YAHOO_SECTORS = {
    "Technology": "Information technology", "Consumer Cyclical": "Consumer discretionary",
    "Consumer Defensive": "Consumer staples", "Healthcare": "Health care",
    "Financial Services": "Financials", "Communication Services": "Communication services",
    "Industrials": "Industrials", "Energy": "Energy", "Basic Materials": "Materials",
    "Real Estate": "Real estate", "Utilities": "Utilities",
}
NOT_A_SECTOR = {"Index fund", "ETF", "Other"}


def lookup_symbol(sym, kind=None):
    """(sector, name) from the caches, else Yahoo search (exact ticker match); cached."""
    sectors, names = load_json(SECTORS_FILE, {}), load_json(NAMES_FILE, {})
    sector = SECTOR_OVERRIDES.get(sym) or sectors.get(sym)
    name = NAME_OVERRIDES.get(sym) or names.get(sym)
    if sector and name:
        return sector, name
    q = {}
    try:
        res = json.loads(http_get("https://query2.finance.yahoo.com/v1/finance/search"
                                  f"?q={sym}&quotesCount=5&newsCount=0", timeout=10))
        q = next((x for x in res.get("quotes", []) if x.get("symbol") == sym), {})
    except Exception:  # noqa: BLE001
        pass
    if not sector:
        if kind == "etf" or q.get("quoteType") == "ETF":
            sector = "ETF"
        else:
            sector = YAHOO_SECTORS.get(q.get("sector"), "Other")
        sectors[sym] = sector
        SECTORS_FILE.write_text(json.dumps(sectors, indent=2, sort_keys=True) + "\n")
    if not name:
        name = q.get("longname") or q.get("shortname") or sym
        name = re.sub(r",? (Inc\.?|Incorporated|Corporation|Corp\.?|N\.V\.|plc|Ltd\.?|Co\.)$", "", name)
        names[sym] = name
        NAMES_FILE.write_text(json.dumps(names, indent=2, sort_keys=True) + "\n")
    return sector, name


def normalize_trades(trades):
    out = []
    for t in trades:
        sym, mult = SYMBOL_ALIASES.get(t["symbol"], (t["symbol"], 1.0))
        out.append({**t, "symbol": sym, "units": t["units"] * mult})
    return out


def closed_from_trades(trades, pitches):
    """Round trips (flat -> long/short -> flat) inside the trade history.
    Returns (closed positions, symbols closed out of positions opened before the history began)."""
    books, closed, unmatched = {}, [], set()
    for t in sorted(trades, key=lambda t: t["date"]):
        key = (t["symbol"], t["book"])
        opening = (t["type"] == "BUY") == (t["book"] == "long")
        b = books.get(key)
        if opening:
            if not b:
                b = books[key] = {"opened": t["date"], "pos": 0.0, "ou": 0.0, "oa": 0.0, "cu": 0.0, "ca": 0.0}
            b["pos"] += t["units"]; b["ou"] += t["units"]; b["oa"] += t["amount"]
            continue
        if not b or b["pos"] <= 1e-6:
            unmatched.add(t["symbol"])
            continue
        q = min(t["units"], b["pos"])
        b["pos"] -= q; b["cu"] += q; b["ca"] += t["amount"] * q / t["units"]
        if t["units"] - q > 1e-6:
            unmatched.add(t["symbol"])
        if b["pos"] <= 1e-6:
            del books[key]
            short = t["book"] == "short"
            cost = b["oa"] * b["cu"] / b["ou"]
            gain = (cost - b["ca"]) if short else (b["ca"] - cost)
            sector, name = lookup_symbol(t["symbol"], t.get("kind"))
            p = pitches.get(t["symbol"], {})
            closed.append({
                "symbol": t["symbol"], "name": name, "sector": sector,
                "side": "Short" if short else "Long", "opened": b["opened"], "closedOn": t["date"],
                "qty": b["cu"], "avgCost": b["oa"] / b["ou"], "price": b["ca"] / b["cu"],
                "gain": gain, "gainPct": gain / cost * 100 if cost else 0.0,
                "memo": p.get("memo") or None, "pitched": p.get("pitched") or None,
            })
    return closed, sorted(unmatched)


def actual_history(src, holdings, market):
    """Real performance: the fund from daily account values (net of deposits/withdrawals),
    and each sector from its actual day-by-day holdings rebuilt from the trade history."""
    bench = market[BENCHMARK]
    trades = normalize_trades(src["trades"])
    start = min([date.fromisoformat(t["date"]) for t in trades] +
                [date.fromisoformat(d) for d in src["balances"]])
    dates = [d for d in sorted(bench["adj"]) if d >= start]

    # ---- fund: merge with saved history so it keeps growing past SnapTrade's 1-year window
    saved = load_json(FUND_HISTORY_FILE, {"balances": {}, "flows": {}})
    balances = {**saved["balances"], **src["balances"]}
    flows = {**saved["flows"], **src["flows"]}
    FUND_HISTORY_FILE.parent.mkdir(exist_ok=True)
    FUND_HISTORY_FILE.write_text(json.dumps({"balances": dict(sorted(balances.items())),
                                             "flows": dict(sorted(flows.items()))}, indent=1))
    fund, level, prev_v, prev_d = [], None, None, None
    for d in dates:
        v = balances.get(d.isoformat())
        if v is None or v <= 0:
            fund.append(round(level, 3) if level else None)
            continue
        if prev_v is None:
            level = 100.0
        else:
            f = sum(a for k, a in flows.items() if prev_d < date.fromisoformat(k) <= d)
            level *= (v - f) / prev_v
        fund.append(round(level, 3))
        prev_v, prev_d = v, d

    # ---- holdings by day, walking back from today's positions through the trades
    units = {h["symbol"]: h["qty"] for h in holdings}
    by_day = {}
    for t in trades:
        by_day.setdefault(t["date"], []).append(t)
    # end-of-day units on dates[i] = today's units minus every trade dated after dates[i]
    snaps, trade_days = [None] * len(dates), sorted(by_day)
    j = len(trade_days) - 1
    for i in range(len(dates) - 1, -1, -1):
        while j >= 0 and date.fromisoformat(trade_days[j]) > dates[i]:
            for t in by_day[trade_days[j]]:
                signed = t["units"] if t["type"] == "BUY" else -t["units"]
                units[t["symbol"]] = units.get(t["symbol"], 0.0) - signed
            j -= 1
        snaps[i] = dict(units)

    symbols = {s for snap in snaps for s, u in snap.items() if abs(u) > 1e-6}
    sector_of = {s: lookup_symbol(s)[0] for s in symbols}
    for h in holdings:
        sector_of[h["symbol"]] = h["sector"]
    current = {h["symbol"] for h in holdings}

    def series(members):
        out, level = [100.0], 100.0
        for i in range(1, len(dates)):
            num_, den = 0.0, 0.0
            for s in members:
                u = snaps[i - 1].get(s, 0.0)
                m = market.get(s)
                if abs(u) < 1e-6 or not m:
                    continue
                a0, a1 = m["adj"].get(dates[i - 1]), m["adj"].get(dates[i])
                c0 = m["close"].get(dates[i - 1])
                if not (a0 and a1 and c0):
                    continue
                w = abs(u) * c0
                num_ += (1 if u > 0 else -1) * w * (a1 / a0 - 1)
                den += w
            if den:
                level *= 1 + num_ / den
            out.append(round(level, 3))
        return out

    sectors = {}
    for sec in sorted({v for v in sector_of.values()} - NOT_A_SECTOR):
        members = sorted(s for s in symbols if sector_of.get(s) == sec)
        sectors[sec] = {"series": series(members),
                        "symbols": [s for s in members if s in current],
                        "past": [s for s in members if s not in current]}
    b0 = bench["adj"][dates[0]]
    return {
        "mode": "actual", "benchmark": "S&P 500",
        "dates": [d.isoformat() for d in dates],
        "fund": fund,
        "bench": [round(bench["adj"][d] / b0 * 100, 3) for d in dates],
        "sectors": sectors, "short": [],
        "tradesSince": min(t["date"] for t in trades),
    }


# -------------------------------------------------------------------- main --


def main(path):
    src = load_positions_json(path) if path.endswith(".json") else load_fidelity_csv(path)
    holdings, asof = src["holdings"], src["asOf"]
    rf = src["rf"] if src["rf"] is not None else RISK_FREE_DEFAULT

    pitches = load_json(PITCHES_FILE, {})
    closed, unmatched = load_closed(), []
    if src.get("trades"):
        auto, unmatched = closed_from_trades(normalize_trades(src["trades"]), pitches)
        closed += auto
    traded = [t["symbol"] for t in normalize_trades(src.get("trades", []))]
    market = {}
    for sym in dict.fromkeys([BENCHMARK] + [h["symbol"] for h in holdings + closed] + traded):
        try:
            market[sym] = fetch_market(sym)
        except Exception as e:  # noqa: BLE001
            print(f"  ! no market data for {sym}: {e}")

    if src.get("live"):
        # brokerage prices can lag a day; use the latest market close instead
        for h in holdings:
            m = market.get(h["symbol"])
            if m and m["close"]:
                last = max(m["close"])
                h["price"] = m["close"][last]
                h["value"] = h["qty"] * h["price"]
                asof = max(asof, last)
    enrich(holdings, market, pitches, rf, asof)
    enrich_closed(closed, market, rf)
    history = None
    if BENCHMARK in market:
        history = (actual_history(src, holdings, market) if src.get("balances") and src.get("trades")
                   else backtest(holdings, market))
        attach_sector_etfs(history, market)
    if not history:
        print("  ! skipped performance chart (no benchmark data)")

    data = {
        "asOf": asof.strftime("%B %-d, %Y"),
        "builtAt": datetime.now(timezone.utc).isoformat(timespec="minutes"),
        "rf": rf, "cash": src["cash"], "holdings": holdings, "closed": closed, "history": history,
        "unmatched": [s for s in unmatched if s not in {h["symbol"] for h in holdings}],
    }
    payload = json.dumps(data, separators=(",", ":"))

    template = (HERE / "template.html").read_text()
    logo = "data:image/png;base64," + base64.b64encode((HERE / "brand" / "big-logo-white.png").read_bytes()).decode()
    snippet = (template.replace("/*__DATA__*/null", payload).replace("__LOGO__", logo)
                       .replace("__DATA_URL__", DATA_URL))
    (HERE / "dashboard.html").write_text(snippet)
    page = ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<title>BIG Fund Performance</title></head>"
            "<body style=\"margin:0;padding:0;background:#0d0d0d\">"
            + snippet + "</body></html>")
    (HERE / "preview.html").write_text(page)
    docs = HERE / "docs"
    docs.mkdir(exist_ok=True)
    (docs / "data.json").write_text(payload)
    (docs / "dashboard.html").write_text(snippet)                       # what embed.js loads
    (docs / "embed.js").write_text((HERE / "embed.js").read_text())
    (docs / "index.html").write_text(page.replace(DATA_URL, "") if DATA_URL else page)
    print(f"Built dashboard.html ({len(holdings)} holdings, as of {data['asOf']}, rf {rf:.2%})")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
