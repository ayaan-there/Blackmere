"""Self-test: timeframe buckets must be stable, one row per bucket, and the
open bucket must keep its stamp so live ticks merge into the open candle.
Also verifies the trail-row purge and that bootstrap_payload builds clean.

Run with the REAL date while the market is open (no preview env): the local
JSON store is used, Supabase is never touched.
"""
import os, sys, json
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "web")]
os.environ["BLACKMERE_NO_FEED"] = "1"
os.environ.pop("BLACKMERE_PREVIEW_DAY", None)          # real date, market open

CACHE = ROOT / "data" / "cache" / "cloud_store.json"
CACHE.parent.mkdir(parents=True, exist_ok=True)
if CACHE.exists():
    CACHE.unlink()

import data_loader          # noqa: E402
data_loader.fetch_futures_ltp = lambda ttl=60: 25998.0

import core, refresh        # noqa: E402
from store import STORE     # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
DAY = core.today_str()
base = datetime.now(IST).replace(hour=9, minute=15, second=0, microsecond=0)

failures = []
def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ((" :: " + detail) if detail and not cond else ""))
    if not cond:
        failures.append(name)


def add_minute(i, price):
    """1s bars for market minute i (09:15 + i) + one OI sample."""
    dt = base + timedelta(minutes=i)
    rows = [{"day": DAY, "tf": "1s", "ts": (dt + timedelta(seconds=s)).isoformat(),
             "o": price + s * .1, "h": price + s * .1 + 3, "l": price + s * .1 - 3,
             "c": price + s * .1 + 1} for s in range(0, 60, 4)]
    STORE.upsert("price_bars", rows)
    STORE.upsert("oi_samples", [{"day": DAY, "ts": dt.isoformat(), "spot": price,
                                 "call_oi": 1e6, "put_oi": 1.1e6, "total_oi": 2.1e6}])


def bars_tf(tf):
    return STORE.fetch("price_bars", filters={"day": DAY, "tf": tf}, order="ts.asc")

# --- trail pollution like the pre-fix writer left behind --------------------
STORE.upsert("price_bars", [{"day": DAY, "tf": "3", "ts": base.isoformat(),
                             "o": 1.0, "h": 1.0, "l": 1.0, "c": 1.0}])
STORE.upsert("session_rows", [{"day": DAY, "tf": "3", "ts": base.isoformat(),
                               "close": 1.0, "future": 0.0, "vwap": 1.0,
                               "fut_vwap": 0.0, "call": 0.0, "put": 0.0,
                               "diff": 0.0, "pcr": 0.0, "state": "FLAT",
                               "state_c": "n", "sig": "SELL", "oi_as_of": ""}])

for i in range(33):                       # 09:15 .. 09:47
    add_minute(i, 25400 + i * 5)

refresh._rows_cycle()                     # cycle 1: purge + rebuild

def expected(mins, upto):
    """Bucket labels aligned from midnight — same math as the frontend's
    handleTick and the backend bucketing."""
    out = []
    for k in range(0, upto + 1):
        dt = base + timedelta(minutes=k)
        m = dt.hour * 60 + dt.minute
        label = f"{(m // mins * mins) // 60:02d}:{(m // mins * mins) % 60:02d}"
        if not out or out[-1] != label:
            out.append(label)
    return out

for tf, mins in (("1m", 1), ("3", 3), ("5", 5), ("9", 9), ("15", 15)):
    got = bars_tf(tf)
    stamps = [str(g["ts"])[11:16] for g in got]
    want = expected(mins, 32)
    check(f"tf={tf} one row per bucket ({len(want)})", stamps == want,
          f"got n={len(stamps)} {stamps[:6]}..{stamps[-2:]} want n={len(want)} {want[:6]}")

# --- cycle 2: open bucket keeps its stamp, no trail appears -----------------
add_minute(33, 25570)                     # 09:48 opens a new bucket
refresh._rows_cycle()
g3 = bars_tf("3")
stamps = [str(g["ts"])[11:16] for g in g3]
want = expected(3, 33)
check("tf=3 still one row per bucket after cycle 2", stamps == want,
      f"got n={len(stamps)} last={stamps[-3:]}")
check("no trail rows for tf=15", len(bars_tf("15")) == len(expected(15, 33)),
      str([str(g['ts'])[11:16] for g in bars_tf('15')]))

# --- open 3m bucket value updates in place ----------------------------------
row = [g for g in g3 if str(g["ts"])[11:16] == "09:48"]
check("open bucket exists with start label", len(row) == 1, str(stamps[-3:]))

# --- session rows carry per-bucket futures and correct labels ---------------
srows = STORE.fetch("session_rows", filters={"day": DAY, "tf": "5"}, order="ts.asc")
check("session rows tf=5 bucketed", len(srows) == len(expected(5, 33)),
      str(len(srows)))
check("session rows tf=5 fut never fabricated",
      all(float(r["future"]) in (0.0, 25998.0) for r in srows))

# --- bootstrap payload builds (snapshot loop regression) --------------------
payload = core.bootstrap_payload()
check("bootstrap bars present for all TFs",
      all(len(payload["bars"][k]) > 0 for k in ("1s", "1m", "3", "5", "9", "15")),
      str({k: len(v) for k, v in payload["bars"].items()}))
check("bootstrap rows present", all(len(payload["rows_by_tf"][k]) > 0
      for k in ("1s", "1m", "3", "5", "9", "15")))
check("bootstrap 1s capped at 3600", len(payload["bars"]["1s"]) <= 3600)

# --- wake-up late: mirror starting late still yields full 1m timeline -------
core._ONES = [b for b in core._ONES if str(b["ts"])[11:16] >= "09:40"]   # simulate
core.invalidate_m1()
series = core.m1_series()
check("m1_series keeps closed history when mirror is late",
      str(series[0]["ts"])[11:16] == "09:15" and len(series) >= 34,
      f"{str(series[0]['ts'])[11:16]} n={len(series)}")

print()
print("RESULT:", "ALL PASS" if not failures else f"{len(failures)} FAILURES: {failures}")
sys.exit(1 if failures else 0)
