# KSEI Foreign Flow

Public, monthly-updated dashboard of foreign ownership changes in Indonesian
equities, derived from the official KSEI month-end ownership archive
(`BalanceposEfekYYYYMMDD.zip`).

Live: https://yufyfirdiansyah.github.io/ksei-foreign-flow/

The page also has gated **DAILY** and **WEEKLY** tabs. Their data and auth are
served by the private `ksei-daily-api` Vercel project (Turso store, IDX daily
summary, GitHub Actions primary fetch plus local fallback).

## How it works

```text
KSEI page (monthly zip, ~124 KB)
  -> GitHub Actions (days 2-8, 03:00 UTC / 10:00 WIB)
  -> build/build_data.py --ensure --build
  -> data/snapshots/YYYY-MM.json (committed when a new month appears)
  -> dist/index.html (single-file dashboard)
  -> GitHub Pages
```

- **Data**: KSEI month-end ownership balances. `foreign flow` = change in
  foreign-held shares month-over-month × latest price (IDR). It is a derived
  ownership metric, **not** daily net foreign trading flow.
- **Flags**: `CA` (share count changed, e.g. split/rights) and `RECLASS`
  (|Δ foreign ownership| >= 10 pp). Flagged tickers are excluded from
  aggregates/charts/screener by default; use the toggle to include them.
- **Coverage**: 1.000+ EQUITY instruments per month, 11 months of 2026.

## Run locally

```bash
python build/build_data.py            # fetch missing snapshots + build
python build/build_data.py --ensure   # fetch only
python build/build_data.py --build    # build from local snapshots
```

Output: `dist/index.html` (open directly in a browser).

## Monthly operation

Fully automatic. GitHub Actions fetches the newest published month, commits the
snapshot, rebuilds and deploys. If a month is not published yet, the previous
snapshot stays live. A manual run can be triggered from the Actions tab
(`workflow_dispatch`).

## Fallback (VPS)

If GitHub-hosted runners ever get blocked by KSEI, a dedicated one-shot fetcher
can run on the Currenomy VPS and commit snapshots to this repo. It is isolated
from the Currenomy backend/container and only writes `data/snapshots/*.json`.

## Source & disclaimer

Source: KSEI (`ksei.co.id`), public month-end ownership data. For information
only, not investment advice.
