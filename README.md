# BIG fund dashboard

A dark, Garamond-set dashboard of the fund's holdings for the Squarespace site.

## Update by hand (CSV)

1. Fidelity → Positions → Download (CSV).
2. `python3 build.py ~/Downloads/Portfolio_Positions_<date>.csv`
3. Paste all of `dashboard.html` into the Squarespace Code Block.

## Automatic daily updates (SnapTrade → GitHub Pages)

Once this is set up, the Squarespace snippet loads fresh numbers from GitHub Pages
every time someone opens the page. Nothing needs to be pasted again.

1. **SnapTrade account.** Sign up at snaptrade.com and copy your Client ID and Consumer Key.
   Confirm that it supports Fidelity *Corporation* accounts before you go further.
2. **Connect Fidelity (one time, on your laptop):**
   ```sh
   pip install snaptrade-python-sdk
   export SNAPTRADE_CLIENT_ID=...  SNAPTRADE_CONSUMER_KEY=...
   # export SNAPTRADE_KEY_TYPE=personal   # only if SnapTrade gave you a personal key
   python3 snaptrade_sync.py connect
   ```
   Open the printed link and sign in to Fidelity on SnapTrade's page. The connection is read-only.
   The SnapTrade user ID and secret are saved to `.env`. That file is git-ignored, so never commit it.
3. **Test it:** `python3 snaptrade_sync.py export && python3 build.py positions.json`
4. **GitHub repo.** Push this folder to a new repo. Then, in the repo's Settings:
   - *Secrets and variables → Actions → Secrets*: add `SNAPTRADE_CLIENT_ID`,
     `SNAPTRADE_CONSUMER_KEY`, `SNAPTRADE_USER_ID` and `SNAPTRADE_USER_SECRET` (the last two are in `.env`).
   - *Variables*: add `BIG_DATA_URL` = `https://<github-user>.github.io/<repo>/data.json`.
   - *Pages*: deploy from branch `main`, folder `/docs`.
5. Run the workflow once (*Actions → Update dashboard → Run workflow*). After that, paste the
   new `dashboard.html` into Squarespace **one last time**. From then on, the workflow
   refreshes the data every weekday after the close.

## Pitch info

`pitches.json` holds each holding's pitch date (`YYYY-MM-DD`), memo link and Long/Short side.
When a pitch date is set, that holding's sparkline and Sharpe ratio start from that date
instead of covering the past year.

## Closed positions

Add one row per closed trade to `closed_positions.csv`, then rebuild. They appear under the **Closed** toggle.

```csv
Symbol,Name,Sector,Side,Opened,Closed,Shares,Entry,Exit,Memo
AS,Amer Sports,Consumer discretionary,Long,2026-10-20,2026-11-25,100,30.31,31.26,https://...
```

Dates are `YYYY-MM-DD`. Entry and Exit are per-share prices. Side is `Long` or `Short`.
Name, Sector and Memo are optional.

## Notes

- Account numbers never leave `build.py`/`snaptrade_sync.py`. Accounts are renamed through `ACCOUNT_LABELS`.
- Sectors come from Fidelity CSV builds (cached in `sectors.json`). A new ticker that first
  arrives through SnapTrade shows as "Other" until you either run a CSV build or add it to `sectors.json`.
- The S&P 500 chart is a backtest of today's holdings, not the fund's real track record.
