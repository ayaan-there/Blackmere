"""Seed the local JSON store with today-shaped 1s bars + OI samples, then run
one writer cycle so TF bars/rows exist for UI testing."""
import os, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "web")]
os.environ["BLACKMERE_PREVIEW_DAY"] = "2026-12-03"
os.environ["BLACKMERE_NO_FEED"] = "1"

CACHE = ROOT / "data" / "cache" / "cloud_store.json"
CACHE.parent.mkdir(parents=True, exist_ok=True)
if CACHE.exists():
    CACHE.unlink()

from store import STORE          # noqa: E402
IST = timezone(timedelta(hours=5, minutes=30))
DAY = "2026-12-03"
base = datetime.now(IST).replace(second=0, microsecond=0)

import data_loader               # noqa: E402
data_loader.fetch_futures_ltp = lambda ttl=60: 25998.0

for i in range(-14, 1):
    dt = base + timedelta(minutes=i)
    ts = dt.isoformat()
    price = 25400 + (i + 14) * 8
    rows = [{"day": DAY, "tf": "1s", "ts": (dt + timedelta(seconds=s)).isoformat(),
             "o": price + s * .2, "h": price + s * .2 + 3, "l": price + s * .2 - 3,
             "c": price + s * .2 + 1} for s in range(0, 60, 4)]
    STORE.upsert("price_bars", rows)
    STORE.upsert("oi_samples", [{"day": DAY, "ts": ts, "spot": price,
                                 "call_oi": 1_000_000.0 + i * 5e3,
                                 "put_oi": 1_100_000.0 + i * 4e3,
                                 "total_oi": 2_100_000.0}])

import refresh                   # noqa: E402
refresh._rows_cycle()
print("seeded:",
      {t: len(STORE.fetch("price_bars", filters={"day": DAY, "tf": t}))
       for t in ("1s", "1m", "3", "5")},
      "rows:", {t: len(STORE.fetch("session_rows", filters={"day": DAY, "tf": t}))
                for t in ("1s", "1m", "3")})
