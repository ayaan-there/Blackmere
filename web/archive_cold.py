"""Cold archive: move finished days out of Supabase hot tables into Parquet.

The live app only ever reads TODAY (core.today_str()), so history older than
the hot window costs Supabase disk + egress for zero benefit. This job exports
each finished day's primitives (1s bars, OI samples, session rows, futures
samples slice) to compressed Parquet under archive/<day>/, verifies row counts
AND a content checksum against the database, and only then deletes the rows.
`session_rows` is archived too: it preserves the historical as-of FUT/VWAP
values exactly as displayed, at trivial size.

Regenerating session_rows from primitives is also possible (refresh._rows_cycle
logic) - but with the rows archived there is no need to trust regeneration.

Run manually:   python web/archive_cold.py [--dry-run] [--keep-days N]
Hot window default: today + previous 6 trading days (7 distinct days kept).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from store import STORE, fetch_all  # noqa: E402

ARCHIVE_DIR = ROOT / "archive"
KEEP_DAYS = 7


def _checksum(rows: list, cols: list) -> str:
    h = hashlib.sha256()
    for r in rows:
        h.update(json.dumps([r.get(c) for c in cols], sort_keys=True).encode())
    return h.hexdigest()


def _table_days(table: str) -> list[str]:
    rows = STORE.fetch(table, columns="day", order="day.asc", limit=1000)
    # Distinct days via one probe per distinct value is not available over REST;
    # fall back to a full light scan when the table is price_bars-sized.
    if len(rows) >= 1000:
        rows = fetch_all(table, columns="day", order="day.asc")
    return sorted({str(r.get("day", ""))[:10] for r in rows if r.get("day")})


def _write_parquet(rows: list, path: Path) -> None:
    import pandas as pd
    df = pd.DataFrame(rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path, index=False, compression="snappy")


def archive_day(day: str, delete: bool) -> dict:
    """Export one day, verify, optionally delete. Returns summary dict."""
    out = ARCHIVE_DIR / day
    summary = {"day": day, "deleted": False}

    jobs = [
        ("price_bars_1s", "price_bars", {"day": day, "tf": "1s"},
         ["day", "tf", "ts", "o", "h", "l", "c"]),
        ("session_rows", "session_rows", {"day": day},
         ["day", "tf", "ts", "close", "future", "vwap", "fut_vwap", "call",
          "put", "diff", "pcr", "state", "state_c", "sig", "oi_as_of"]),
        ("oi_samples", "oi_samples", {"day": day},
         ["day", "ts", "spot", "call_oi", "put_oi", "total_oi"]),
    ]
    for label, table, filters, cols in jobs:
        rows = fetch_all(table, filters=filters, order="ts.asc")
        summary[label] = len(rows)
        if not rows:
            continue
        rows = sorted(rows, key=lambda r: (str(r.get("tf", "")), str(r.get("ts", ""))))
        want = _checksum(rows, cols)
        path = out / f"{label}.parquet"
        _write_parquet(rows, path)
        # Re-read the file and verify count + checksum before any delete.
        import pandas as pd
        back = pd.read_parquet(path).to_dict("records")
        got = _checksum(back, cols)
        if len(back) != len(rows) or got != want:
            raise RuntimeError(
                f"VERIFY FAILED {label} {day}: db={len(rows)} file={len(back)} "
                f"checksum match={got == want} - refusing to delete")
        summary[label + "_bytes"] = path.stat().st_size

    # Futures minute-samples slice for this day (from the shared cache list).
    fut = STORE.get_cache("fut_samples") or []
    slice_rows = [{"ts": str(ts), "future": float(v)} for ts, v in fut
                  if str(ts)[:10] == day]
    if slice_rows:
        _write_parquet(slice_rows, out / "fut_samples.parquet")
        summary["fut_samples"] = len(slice_rows)

    if delete:
        STORE.delete("price_bars", {"day": day, "tf": "1s"})
        STORE.delete("session_rows", {"day": day})
        STORE.delete("oi_samples", {"day": day})
        summary["deleted"] = True
    return summary


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true",
                    help="export + verify only, delete nothing")
    ap.add_argument("--keep-days", type=int, default=KEEP_DAYS,
                    help="distinct trading days to keep hot (default 7)")
    args = ap.parse_args()

    if not STORE.enabled:
        print("[archive] SUPABASE_URL/KEY not set - refusing to run against local fallback")
        return 1

    days = _table_days("price_bars")
    if len(days) <= args.keep_days:
        print(f"[archive] {len(days)} day(s) present, hot window {args.keep_days}: nothing to archive")
        return 0
    cold = days[: len(days) - args.keep_days]
    print(f"[archive] days present: {days}")
    print(f"[archive] archiving {len(cold)} cold day(s): {cold} "
          f"({'DRY RUN' if args.dry_run else 'export+verify+delete'})")

    total_bytes = 0
    for day in cold:
        s = archive_day(day, delete=not args.dry_run)
        for k, v in s.items():
            if k.endswith("_bytes"):
                total_bytes += v
        print(f"[archive] {day}: 1s={s.get('price_bars_1s', 0)} "
              f"session={s.get('session_rows', 0)} oi={s.get('oi_samples', 0)} "
              f"fut={s.get('fut_samples', 0)} deleted={s['deleted']} "
              f"parquet={sum(v for k, v in s.items() if k.endswith('_bytes')) / 1024:.0f} KiB")
    print(f"[archive] done. total parquet: {total_bytes / 1024 / 1024:.2f} MiB "
          f"under {ARCHIVE_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
