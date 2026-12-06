#!/usr/bin/env python3
"""KSEI Foreign Flow - monthly fetcher and static dashboard builder.

Fetches the public KSEI month-end ownership archive (BalanceposEfekYYYYMMDD.zip),
stores one compact snapshot per month in data/snapshots/YYYY-MM.json, then builds
a single-file dashboard (dist/index.html) with all available months embedded.

Usage:
    python build/build_data.py                 # ensure + build
    python build/build_data.py --ensure        # fetch missing snapshots only
    python build/build_data.py --build         # build from local snapshots
    python build/build_data.py --months 2026-01,2026-02 --ensure
    python build/build_data.py --strict        # fail if a published month is missing
"""

from __future__ import annotations

import argparse
import io
import json
import re
import sys
import time
import urllib.error
import urllib.request
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SNAP_DIR = ROOT / "data" / "snapshots"
TEMPLATE = ROOT / "build" / "template.html"
DEFAULT_OUT = ROOT / "dist"
KSEI_PAGE = "https://www.ksei.co.id/id/publikasi/data-dan-statistik/kepemilikan-efek"
ZIP_URL = "https://www.ksei.co.id/storage/Download/BalanceposEfek{date}.zip"
START_YEAR = 2026
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/zip,*/*;q=0.8",
}


def log(msg: str) -> None:
    print(msg, flush=True)


def http_request(url: str, method: str = "GET", retries: int = 3, timeout: int = 45):
    last = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers=HEADERS, method=method)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status != 200:
                    raise RuntimeError("HTTP %s" % resp.status)
                return resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            last = exc
        except Exception as exc:  # network/SSL/timeout
            last = exc
        if attempt < retries:
            time.sleep(1.5 * attempt)
    log("  ! request failed: %s (%s)" % (url, last))
    return None


def page_links() -> dict[str, str]:
    """Return {YYYYMMDD: zip_url} from the KSEI ownership page."""
    body = http_request(KSEI_PAGE)
    if not body:
        log("  ! cannot read KSEI page; using local snapshots only")
        return {}
    text = body.decode("utf-8", errors="ignore")
    found: dict[str, str] = {}
    for match in re.finditer(r"https://www\.ksei\.co\.id/storage/Download/BalanceposEfek(\d{8})\.zip", text):
        found[match.group(1)] = match.group(0)
    log("  page links: %d (%s..%s)" % (len(found), min(found) if found else "-", max(found) if found else "-"))
    return found


def candidate_dates(year: int, month: int) -> list[str]:
    """Last few calendar days of a month, newest first."""
    if month == 12:
        nxt = date(year + 1, 1, 1)
    else:
        nxt = date(year, month + 1, 1)
    out = []
    for back in range(4):
        d = date.fromordinal(nxt.toordinal() - 1 - back)
        out.append(d.strftime("%Y%m%d"))
    return out


def find_zip_for_month(year: int, month: int, links: dict[str, str]):
    """Return (YYYYMMDD, url, zip_bytes) for the first real zip of the month.

    KSEI answers 200 with an HTML page for non-existent dates, so validate the
    ZIP magic bytes instead of trusting HEAD/status codes.
    """
    prefix = "%04d%02d" % (year, month)
    ordered = [(ymd, url) for ymd, url in sorted(links.items(), reverse=True) if ymd.startswith(prefix)]
    ordered += [(ymd, ZIP_URL.format(date=ymd)) for ymd in candidate_dates(year, month)]
    seen = set()
    for ymd, url in ordered:
        if url in seen:
            continue
        seen.add(url)
        raw = http_request(url, retries=1)
        if raw and raw[:2] == b"PK":
            return ymd, url, raw
    return None


def safe_int(value) -> int:
    try:
        return int(float(str(value).replace(",", "").strip()))
    except (TypeError, ValueError):
        return 0


def parse_balancepos(raw: bytes) -> dict:
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        names = [n for n in archive.namelist() if n.lower().endswith(".txt")]
        if not names:
            raise ValueError("zip has no .txt entry")
        payload = archive.read(names[0]).decode("utf-8", errors="ignore")

    tickers: dict[str, dict] = {}
    total_rows = 0
    equity_rows = 0
    with io.StringIO(payload) as handle:
        next(handle, None)
        for line in handle:
            parts = line.rstrip("\n").split("|")
            if len(parts) < 25:
                continue
            total_rows += 1
            if parts[2].strip() != "EQUITY":
                continue
            code = parts[1].strip()
            if not code:
                continue
            local = [safe_int(parts[5 + i]) for i in range(9)]
            foreign = [safe_int(parts[15 + i]) for i in range(9)]
            tickers[code] = {
                "px": safe_int(parts[4]),
                "sec": safe_int(parts[3]),
                "f": safe_int(parts[24]),
                "l": safe_int(parts[14]),
                "lid": local[4],
                "lmf": local[5],
                "lpf": local[2],
                "mix": [local[i] + foreign[i] for i in range(9)],
            }
            equity_rows += 1

    if total_rows < 3000 or equity_rows < 900:
        raise ValueError("suspicious row count: total=%d equity=%d" % (total_rows, equity_rows))
    return {"tickers": tickers, "total_rows": total_rows, "equity_rows": equity_rows}


def snapshot_path(month: str) -> Path:
    return SNAP_DIR / (month + ".json")


def fetch_snapshot(year: int, month: int, links: dict[str, str]) -> bool:
    month_key = "%04d-%02d" % (year, month)
    target = snapshot_path(month_key)
    if target.exists():
        return True
    found = find_zip_for_month(year, month, links)
    if not found:
        log("  - %s: not published yet" % month_key)
        return False
    ymd, url, raw = found
    log("  + %s: downloading %s" % (month_key, url.rsplit("/", 1)[-1]))
    try:
        parsed = parse_balancepos(raw)
    except Exception as exc:
        log("  ! %s: parse failed (%s)" % (month_key, exc))
        return False
    iso_date = "%s-%s-%s" % (ymd[:4], ymd[4:6], ymd[6:])
    snapshot = {
        "date": iso_date,
        "month": month_key,
        "source": "KSEI BalanceposEfek%s.zip" % ymd,
        "equity_rows": parsed["equity_rows"],
        "total_rows": parsed["total_rows"],
        "tickers": parsed["tickers"],
    }
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(snapshot, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    log("  = %s: %d equities, %.1f KB" % (month_key, parsed["equity_rows"], target.stat().st_size / 1024))
    return True


def load_snapshots() -> list[dict]:
    snaps = []
    for path in sorted(SNAP_DIR.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            log("  ! skip %s (%s)" % (path.name, exc))
            continue
        if data.get("date") and data.get("tickers"):
            snaps.append(data)
    snaps.sort(key=lambda s: s["date"])
    return snaps


def ensure(months_filter: set[str] | None, strict: bool) -> int:
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    links = page_links()
    existing = load_snapshots()
    existing_months = {s["month"] for s in existing}

    if links:
        latest_ymd = max(links)
        latest_year, latest_month = int(latest_ymd[:4]), int(latest_ymd[4:6])
    else:
        # Page unavailable: still try the most recent completed month directly.
        today = datetime.now(timezone.utc).date()
        latest_year, latest_month = (today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)

    required = []
    year, month = START_YEAR, 1
    while (year, month) <= (latest_year, latest_month):
        required.append("%04d-%02d" % (year, month))
        month += 1
        if month > 12:
            year, month = year + 1, 1

    if months_filter:
        required = [m for m in required if m in months_filter]

    missing = [m for m in required if m not in existing_months]
    log("ensure: latest published=%02d/%04d, required=%d, missing=%d" % (latest_month, latest_year, len(required), len(missing)))

    failed = []
    for month_key in missing:
        y, m = int(month_key[:4]), int(month_key[5:7])
        if not fetch_snapshot(y, m, links):
            failed.append(month_key)

    if failed:
        log("ensure: unavailable=%s" % ", ".join(failed))
        if strict:
            return 2
    log("ensure: %d snapshots available" % len(load_snapshots()))
    return 0


def check_upstream() -> int:
    links = page_links()
    if not links:
        log("check: cannot reach KSEI page")
        return 3
    ymd = max(links)
    url = links[ymd]
    log("check: latest %s -> %s" % (ymd, url))
    raw = http_request(url)
    if not raw:
        log("check: zip download failed")
        return 3
    if raw[:2] != b"PK":
        log("check: response is not a zip (first bytes=%r)" % raw[:16])
        return 3
    try:
        parsed = parse_balancepos(raw)
    except Exception as exc:
        log("check: parse failed (%s)" % exc)
        return 3
    log("check: OK zip %.1f KB, %d equities, %d total rows" % (len(raw) / 1024, parsed["equity_rows"], parsed["total_rows"]))
    return 0


def build(out_dir: Path) -> int:
    snaps = load_snapshots()
    if not snaps:
        log("build: no snapshots found")
        return 2

    months = [s["date"] for s in snaps]
    codes = set()
    for snap in snaps:
        codes.update(snap["tickers"].keys())

    tickers = []
    for code in sorted(codes):
        px, sec, f, l, lid, lmf, lpf, mix = [], [], [], [], [], [], [], []
        for snap in snaps:
            rec = snap["tickers"].get(code)
            if rec:
                px.append(rec["px"]); sec.append(rec["sec"]); f.append(rec["f"]); l.append(rec["l"])
                lid.append(rec["lid"]); lmf.append(rec["lmf"]); lpf.append(rec["lpf"]); mix.append(rec["mix"])
            else:
                px.append(None); sec.append(None); f.append(None); l.append(None)
                lid.append(None); lmf.append(None); lpf.append(None); mix.append(None)
        tickers.append([code, px, sec, f, l, lid, lmf, lpf, mix])

    payload = {"months": months, "tickers": tickers}
    blob = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    template = TEMPLATE.read_text(encoding="utf-8")
    if "/*__PAYLOAD__*/" not in template:
        log("build: template placeholder not found")
        return 2
    html = template.replace("/*__PAYLOAD__*/", "window.KSEI_DATA = " + blob + ";")

    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / "index.html"
    target.write_text(html, encoding="utf-8")
    log("build: %d months (%s -> %s), %d tickers" % (len(months), months[0], months[-1], len(tickers)))
    log("build: payload %.1f KB, output %.1f KB -> %s" % (len(blob) / 1024, target.stat().st_size / 1024, target))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ensure", action="store_true", help="fetch missing KSEI snapshots")
    parser.add_argument("--build", action="store_true", help="build dist/index.html")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="output directory")
    parser.add_argument("--months", default="", help="comma separated YYYY-MM filter for --ensure")
    parser.add_argument("--strict", action="store_true", help="fail if a published month cannot be fetched")
    parser.add_argument("--check", action="store_true", help="check KSEI connectivity/download only")
    args = parser.parse_args()

    if args.check:
        return check_upstream()

    do_ensure = args.ensure or not args.build
    do_build = args.build or not args.ensure
    months_filter = {m.strip() for m in args.months.split(",") if m.strip()} or None

    if do_ensure:
        code = ensure(months_filter, args.strict)
        if code:
            return code
    if do_build:
        return build(Path(args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
