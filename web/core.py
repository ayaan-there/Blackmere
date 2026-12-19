"""Cloud-safe data core: TODAY-ONLY, no Streamlit, no recorded fallbacks.

Every value returned here comes from a live source or from today's persisted
rows. If nothing exists yet, empty values are returned — never another day's
data and never synthetic data.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import config
import data_loader
import nse_live
import structure

from store import STORE, fetch_all

IST = timezone(timedelta(hours=5, minutes=30))
TFS = (3, 5, 9, 15)
TTL = {"spot": 60, "oi": 30, "nse": 30, "bars": 120, "global": 30}

# Exact tracked lists, in the order requested. No extra rows are shown.
SECTOR_SPECS = [
    ("GIFT NIFTY", "__gift__"),
    ("NIFTY 50", "NIFTY 50"),
    ("NIFTY MIDCAP 50", "NIFTY MIDCAP 50"),
    ("NIFTY SMALLCAP 50", "NIFTY SMALLCAP 50"),
    ("NIFTY BANK", "NIFTY BANK"),
    ("NIFTY IT", "NIFTY IT"),
    ("NIFTY AUTO", "NIFTY AUTO"),
    ("NIFTY PHARMA", "NIFTY PHARMA"),
    ("NIFTY HEALTHCARE", "NIFTY HEALTHCARE INDEX"),
    ("NIFTY METAL", "NIFTY METAL"),
    ("NIFTY RETAIL", "NIFTY RETAIL"),
    ("NIFTY FMCG", "NIFTY FMCG"),
    ("NIFTY ENERGY", "NIFTY ENERGY"),
    ("NIFTY INFRASTRUCTURE", "NIFTY INFRASTRUCTURE"),
    ("NIFTY SERVICES SECTOR", "NIFTY SERVICES SECTOR"),
]
GLOBAL_SPECS = [
    ("US · United States NASDAQ 100", "%5ENDX"),
    ("CN · China Hang Seng", "%5EHSCE"),
    ("JP · Japan Nikkei 225", "%5EN225"),
    ("KR · South Korea KOSPI", "%5EKS11"),
    ("HK · Hong Kong Hang Seng Index", "%5EHSI"),
    ("AU · Australia ASX 200", "%5EAXJO"),
    ("FR · France CAC 40", "%5EFCHI"),
    ("DE · Germany DAX 40", "%5EGDAXI"),
    ("GB · United Kingdom FTSE 100", "%5EFTSE"),
    ("EU · Europe Euro Stoxx 50", "%5ESTOXX50E"),
    ("RU · Russia MOEX Russia Index", "MISSING"),
    ("CA · Canada S&P/TSX Composite", "%5EGSPTSE"),
]

_cache: dict[str, tuple[float, object]] = {}
_locks = {k: threading.Lock() for k in ("spot", "oi", "nse", "global")}


PREVIEW_DAY = os.getenv("BLACKMERE_PREVIEW_DAY", "")
PIVOT_DAY = os.getenv("BLACKMERE_PIVOT_DAY", "")   # local preview override only


def today_str() -> str:
    return PREVIEW_DAY or datetime.now(IST).strftime("%Y-%m-%d")


def market_open() -> bool:
    if PREVIEW_DAY:
        return True
    now = datetime.now(IST)
    if now.weekday() >= 5:
        return False
    return 8 * 60 + 45 <= now.hour * 60 + now.minute <= 16 * 60 + 15


def service_window_open() -> bool:
    """08:00–16:45 IST on weekdays: 45m warm-up before the 08:45 open and
    30m cool-down after the 16:15 close. Outside this, the free instance is
    allowed to sleep so monthly free hours are not exhausted."""
    if PREVIEW_DAY:
        return True
    now = datetime.now(IST)
    if now.weekday() >= 5:
        return False
    m = now.hour * 60 + now.minute
    return 8 * 60 <= m <= 16 * 60 + 45


def _cached(key: str, fn):
    hit = _cache.get(key)
    now = time.time()
    if hit and now - hit[0] < TTL[key]:
        return hit[1]
    with _locks[key]:
        hit = _cache.get(key)
        now = time.time()
        if hit and now - hit[0] < TTL[key]:
            return hit[1]
        value = fn()
        _cache[key] = (now, value)
        return value


def live_spot():
    def get():
        try:
            if config.LIVE_ENABLED and config.all_credentials_present():
                return data_loader.fetch_live_ltp("NIFTY 50", "99926000")
        except Exception:
            pass
        return None
    return _cached("spot", get)


def angel_oi(atm50=None):
    def get():
        try:
            if config.LIVE_ENABLED and config.all_credentials_present():
                return data_loader.fetch_live_oi_chain(atm50)
        except Exception:
            pass
        return None
    return _cached("oi", get)


def get_live():
    def get():
        try:
            return nse_live.all_data()
        except Exception:
            return {}
    return _cached("nse", get)


def _yahoo_one(symbol: str):
    if symbol == "MISSING":
        return None
    try:
        u = ("https://query1.finance.yahoo.com/v8/finance/chart/" + symbol
             + "?range=1d&interval=1d")
        r = urllib.request.urlopen(urllib.request.Request(
            u, headers={"User-Agent": "Mozilla/5.0"}), timeout=8)
        m = json.loads(r.read())["chart"]["result"][0]["meta"]
        p = m.get("regularMarketPrice")
        pc = m.get("chartPreviousClose") or m.get("previousClose") or p
        return (round(float(p), 2) if p else None,
                round((float(p) / float(pc) - 1) * 100, 2) if p and pc else None)
    except Exception:
        return None


def fetch_global():
    def get():
        with ThreadPoolExecutor(max_workers=8) as ex:
            vals = list(ex.map(lambda s: _yahoo_one(s[1]), GLOBAL_SPECS))
        return [[label, (v[0] if v else None), (v[1] if v else None)]
                for (label, _), v in zip(GLOBAL_SPECS, vals)]
    return _cached("global", get)


def _tf_key(tf: int) -> str:
    return "1s" if tf == 1 else ("1m" if tf == 0 else str(tf))


def _bars_for(tf: int) -> list:
    return fetch_all("price_bars", filters={"day": today_str(), "tf": _tf_key(tf)},
                     order="ts.asc")


_PREV_SESSION: tuple[str, dict | None] | None = None


def previous_session() -> dict | None:
    """Last trading day before today, from REAL stored 1m bars. Never hardcoded.
    Egress fix: fetch only bars of the latest prior day (single filtered query,
    cached per process-day) instead of every 1m bar ever stored."""
    global _PREV_SESSION
    today = today_str()
    if _PREV_SESSION is not None and _PREV_SESSION[0] == today:
        return _PREV_SESSION[1]
    result = None
    if PIVOT_DAY:
        day = PIVOT_DAY
        bars = fetch_all("price_bars", filters={"day": day, "tf": "1m"},
                         columns="day,ts,o,h,l,c", order="ts.asc")
    else:
        # Latest stored day strictly before today: one row probe, then its bars.
        probe = STORE.fetch("price_bars", filters={"tf": "1m", "day": f"lt.{today}"},
                            columns="day", order="day.desc", limit=1)
        if probe:
            day = str(probe[0].get("day", ""))[:10]
            bars = fetch_all("price_bars", filters={"day": day, "tf": "1m"},
                             columns="day,ts,o,h,l,c", order="ts.asc")
        else:
            bars = []
    if bars:
        result = {"day": day,
                  "high": max(float(b["h"]) for b in bars if b.get("h") is not None),
                  "low": min(float(b["l"]) for b in bars if b.get("l") is not None),
                  "close": float(bars[-1]["c"])}
    _PREV_SESSION = (today, result)
    return result


_PIVOT_CACHE: tuple[str, dict | None] | None = None


def pivot_levels() -> dict | None:
    global _PIVOT_CACHE
    today = today_str()
    if _PIVOT_CACHE is not None and _PIVOT_CACHE[0] == today:
        return _PIVOT_CACHE[1]
    s = previous_session()
    result = None
    if s:
        h, l, c = s["high"], s["low"], s["close"]
        p = (h + l + c) / 3
        rng = h - l
        result = {"day": s["day"], "H": h, "L": l, "C": c,
                  "P": p, "R1": 2 * p - l, "S1": 2 * p - h,
                  "R2": p + rng, "S2": p - rng,
                  "R3": p + 2 * rng, "S3": p - 2 * rng}
    _PIVOT_CACHE = (today, result)
    return result


def indicators(tf: int) -> dict:
    """VWAP from today's real 1m bars; pivot from the last prior trading day."""
    bars = today_bars(tf)
    m1 = m1_bars()
    m1 = sorted(m1, key=lambda b: str(b.get("ts", "")))
    points, cum, count, ptr = [], 0.0, 0, 0
    for b in bars:
        stamp = str(b.get("ts", ""))
        while ptr < len(m1) and str(m1[ptr].get("ts", "")) <= stamp:
            mb = m1[ptr]
            cum += (float(mb["h"]) + float(mb["l"]) + float(mb["c"])) / 3
            count += 1
            ptr += 1
        if count:
            points.append({"ts": stamp, "value": cum / count})
    return {"tf": tf, "vwap": points, "vwap_sum": cum, "vwap_count": count,
            "pivot": pivot_levels(),
            "quality": "OK" if points else "NO DATA"}


def today_bars(tf: int) -> list:
    """Real bars of TODAY. 1s comes from the in-process mirror; higher TFs
    are bucketed from the 1m timeline (closed + live) with stable
    bucket-start labels. Never REST."""
    day = today_str()
    if tf == 1:
        if _ONES is not None and _ONES_DAY == day:
            return list(_ONES)
        rows = _bars_for(1)
    else:
        mins = 1 if tf == 0 else int(tf)
        rows = _from_1m(_bucket_1s(m1_series(), mins), day, mins)
    out = []
    for r in rows:
        ts = str(r.get("ts", ""))
        if not ts.startswith(day):
            continue
        out.append({"d": ts[:10], "t": ts[11:19], "ts": ts,
                    "o": _num(r.get("o")), "h": _num(r.get("h")),
                    "l": _num(r.get("l")), "c": _num(r.get("c"))})
    return out


def today_rows(tf: int) -> list:
    key = "1s" if tf == 1 else ("1m" if tf == 0 else str(tf))
    hit = _ROWS_TTL.get(key)
    if hit and time.time() - hit[0] < 8:
        return hit[1]
    rows = STORE.fetch("session_rows", filters={"day": today_str(), "tf": key},
                       order="ts.asc")
    _ROWS_TTL[key] = (time.time(), rows)
    return rows


def oi_samples() -> list:
    hit = _cache.get("oi_samples")
    if hit and time.time() - hit[0] < 8:
        return hit[1]
    rows = STORE.fetch("oi_samples", filters={"day": today_str()}, order="ts.asc")
    _cache["oi_samples"] = (time.time(), rows)
    return rows


# ---------- in-process 1s bar mirror ----------
# The writer used to re-download every 1s bar of the day (18k+ rows, 20+
# paginated requests) on each 10s cycle. Seeding once and syncing only the
# tail removes that cost entirely; TF bars/rows are derived in memory.
_ONES: list | None = None
_ONES_DAY = ""
_M1: list | None = None
_M1_DAY = ""
_M1_AT = 0.0
_ROWS_TTL: dict[str, tuple[float, list]] = {}


def _bucket_1s(bars: list, mins: int) -> list[list]:
    out, cur, key = [], None, None
    for b in bars:
        hh, mm = [int(x) for x in str(b["t"]).split(":")[:2]]
        k = (hh * 60 + mm) // mins * mins
        if k != key:
            if cur:
                out.append(cur)
            cur, key = [b], k
        else:
            cur.append(b)
    if cur:
        out.append(cur)
    return out


def _bucket_start(t: str, mins: int) -> str:
    """Bucket-START label (HH:MM). Stable for open buckets, so a bucket keeps
    one row while it forms and live ticks merge into the same candle."""
    hh, mm = [int(x) for x in str(t).split(":")[:2]]
    k = (hh * 60 + mm) // mins * mins
    return f"{k // 60:02d}:{k % 60:02d}"


def _map_bar(b: dict) -> dict:
    ts = str(b.get("ts", ""))
    return {"d": ts[:10], "t": ts[11:19], "ts": ts,
            "o": _num(b.get("o")), "h": _num(b.get("h")),
            "l": _num(b.get("l")), "c": _num(b.get("c"))}


def _from_1m(groups: list, day: str, mins: int) -> list:
    out = []
    for g in groups:
        ts = day + "T" + _bucket_start(g[0]["t"], mins) + ":00+05:30"
        out.append({"d": day, "t": ts[11:19], "ts": ts,
                    "o": _num(g[0]["o"]), "h": _num(max(float(x["h"]) for x in g)),
                    "l": _num(min(float(x["l"]) for x in g)), "c": _num(g[-1]["c"])})
    return out


def sync_ones() -> list:
    """Seed today's 1s bars once, then pull only bars newer than what we hold.
    Mirror rows are normalized (d/t/ts/o/h/l/c) so every consumer sees the
    same shape whether it came from the store or the feed."""
    global _ONES, _ONES_DAY
    day = today_str()
    if _ONES is None or _ONES_DAY != day:
        _ONES = [_map_bar(b) for b in
                 fetch_all("price_bars", filters={"day": day, "tf": "1s"}, order="ts.asc")]
        _ONES_DAY = day
        return _ONES
    f = {"day": day, "tf": "1s"}
    if _ONES:
        f["ts"] = "gte." + str(_ONES[-1]["ts"])   # refresh tail (last bar mutates)
    fresh = fetch_all("price_bars", filters=f, order="ts.asc")
    if fresh:
        idx = {b["ts"]: i for i, b in enumerate(_ONES)}
        for b in fresh:
            m = _map_bar(b)
            i = idx.get(m["ts"])
            if i is None:
                _ONES.append(m)
                idx[m["ts"]] = len(_ONES) - 1
            else:
                _ONES[i] = m
    return _ONES


def ones_day() -> str:
    return _ONES_DAY


def m1_bars() -> list:
    global _M1, _M1_AT, _M1_DAY
    # Egress fix: closed 1m bars are immutable, so after the first full pull of
    # the day we only fetch bars at/after the last seen ts (live minute mutates).
    if _M1 is not None and _M1_DAY == today_str():
        if time.time() - _M1_AT < 60:
            return _M1
        f = {"day": today_str(), "tf": "1m"}
        if _M1:
            f["ts"] = "gte." + str(_M1[-1]["ts"])
        fresh = fetch_all("price_bars", filters=f, order="ts.asc")
        if fresh:
            idx = {str(b.get("ts")): i for i, b in enumerate(_M1)}
            for b in fresh:
                i = idx.get(str(b.get("ts")))
                if i is None:
                    _M1.append(b)
                    idx[str(b.get("ts"))] = len(_M1) - 1
                else:
                    _M1[i] = b
            _M1.sort(key=lambda b: str(b.get("ts", "")))
        _M1_AT = time.time()
        return _M1
    _M1 = fetch_all("price_bars", filters={"day": today_str(), "tf": "1m"},
                    order="ts.asc")
    _M1_DAY = today_str()
    _M1_AT = time.time()
    return _M1


def invalidate_m1():
    global _M1, _M1_AT, _M1_DAY
    _M1 = None
    _M1_AT = 0.0
    _M1_DAY = ""


def m1_series() -> list:
    """Today's 1m timeline: closed bars from the store (including any Angel
    One backfill), minutes missing from the store rebuilt from the real 1s
    mirror, and the live current-minute bar from the mirror. Higher TFs are
    bucketed from this so history captured before a late wake-up flows into
    every chart."""
    day = today_str()
    merged = {str(b.get("ts")): b for b in m1_bars()}
    if _ONES is not None and _ONES_DAY == day and _ONES:
        for g in _bucket_1s(_ONES, 1):
            ts = day + "T" + _bucket_start(g[0]["t"], 1) + ":00+05:30"
            if ts not in merged:                     # fill gaps from real ticks
                merged[ts] = {"day": day, "tf": "1m", "ts": ts,
                              "o": g[0]["o"], "h": max(float(x["h"]) for x in g),
                              "l": min(float(x["l"]) for x in g), "c": g[-1]["c"]}
        g = _bucket_1s(_ONES, 1)[-1]
        ts = day + "T" + _bucket_start(g[0]["t"], 1) + ":00+05:30"
        merged[ts] = {"day": day, "tf": "1m", "ts": ts,   # live minute wins
                      "o": g[0]["o"], "h": max(float(x["h"]) for x in g),
                      "l": min(float(x["l"]) for x in g), "c": g[-1]["c"]}
    out = []
    for ts in sorted(merged):
        b = merged[ts]
        if not str(b.get("ts", "")).startswith(day):
            continue
        out.append({"d": day, "t": str(b["ts"])[11:19], "ts": str(b["ts"]),
                    "o": _num(b.get("o")), "h": _num(b.get("h")),
                    "l": _num(b.get("l")), "c": _num(b.get("c"))})
    return out


def invalidate_rows(tf_key: str | None = None):
    if tf_key:
        _ROWS_TTL.pop(tf_key, None)
    else:
        _ROWS_TTL.clear()


def invalidate_oi():
    _cache.pop("oi_samples", None)
    _cache.pop("oi", None)


def _num(v):
    try:
        return float(v)
    except Exception:
        return None


def snapshot(tf: int) -> dict:
    """Payload compatible with the current UI, but today-only and honest."""
    rows = today_rows(tf)
    if PREVIEW_DAY:
        stored = STORE.fetch("price_bars", filters={"day": today_str(), "tf": "3"},
                             order="ts.asc")
        hero = [{"t": str(b.get("ts", ""))[11:16], "o": _num(b.get("o")),
                 "h": _num(b.get("h")), "l": _num(b.get("l")), "c": _num(b.get("c"))}
                for b in stored]
    else:
        hero = [{"t": b.get("t"), "o": _num(b.get("o")), "h": _num(b.get("h")),
                 "l": _num(b.get("l")), "c": _num(b.get("c"))}
                for b in today_bars(3)]
    last = rows[-1] if rows else {}
    nse = get_live() or {}
    spot = live_spot() if not PREVIEW_DAY else (float(last["close"]) if rows else None)
    spot_ok = bool(spot) and market_open() and bool(rows)
    source = ("PREVIEW · " + PREVIEW_DAY) if PREVIEW_DAY else ("TODAY · LIVE" if spot_ok else "NO DATA")

    oi_chain = angel_oi() if not PREVIEW_DAY else None
    if oi_chain is not None and not oi_chain.empty and rows:
        call = float(oi_chain[oi_chain.side == "CE"].oi.sum())
        put = float(oi_chain[oi_chain.side == "PE"].oi.sum())
        last = dict(last, CALL=call, PUT=put, PCR=(put / call if call else 0.0),
                    DIFF=put - call, SIG="BUY" if put > call else "SELL")

    ce = pe = []
    if oi_chain is not None and not oi_chain.empty:
        ce = oi_chain[oi_chain.side == "CE"].groupby("strike").oi.sum().nlargest(8).index.tolist()
        pe = oi_chain[oi_chain.side == "PE"].groupby("strike").oi.sum().nlargest(8).index.tolist()

    i50 = [x for x in (nse.get("indices") or []) if x.get("index") == "NIFTY 50"]
    n50 = i50[0] if i50 else {}
    def table(items, nk, lk, ck, limit):
        out = []
        for x in (items or [])[:limit]:
            v = _num(x.get(lk))
            if v is not None:
                out.append([str(x.get(nk, "")), v, _num(x.get(ck))])
        return out

    gift = nse.get("giftnifty") or {}
    glob = fetch_global()
    all_nse = list(nse.get("indices") or []) + list(nse.get("sectors") or [])
    sectors = []
    for label, src in SECTOR_SPECS:
        if src == "__gift__":
            val, chg = _num(gift.get("LASTPRICE")), _num(gift.get("PERCHANGE"))
        else:
            item = next((x for x in all_nse if x.get("index") == src), None)
            val = _num(item.get("last")) if item else None
            chg = _num(item.get("percentChange")) if item else None
        sectors.append([label, val, chg])

    out_rows = []
    for r in rows:
        out_rows.append({
            "ts": str(r.get("ts", ""))[11:16], "close": _num(r.get("close")) or 0,
            "FUTURE": _num(r.get("future")) or 0, "VWAP": _num(r.get("vwap")) or 0,
            "FUTVWAP": _num(r.get("fut_vwap")) or 0, "CALL": _num(r.get("call")) or 0,
            "PUT": _num(r.get("put")) or 0, "DIFF": _num(r.get("diff")) or 0,
            "PCR": _num(r.get("pcr")) or 0, "STATE": str(r.get("state") or "FLAT"),
            "STATE_C": str(r.get("state_c") or "n"),
            "SIG": str(r.get("sig") or ("BUY" if (_num(r.get("pcr")) or 0) > 1 else "SELL")),
        })
    if out_rows and last:
        out_rows[-1].update(CALL=_num(last.get("CALL")) or out_rows[-1]["CALL"],
                            PUT=_num(last.get("PUT")) or out_rows[-1]["PUT"],
                            PCR=_num(last.get("PCR")) if _num(last.get("PCR")) is not None else out_rows[-1]["PCR"])

    return {
        "tf": tf, "source": source, "hero": hero, "rows": out_rows,
        "bar_age_s": 0 if hero else 10**9,
        "updated": datetime.now(IST).strftime("%d %b %H:%M:%S IST"),
        "index": {"spot": spot if spot_ok else (_num(last.get("close")) if rows else None),
                  "chg": _num(((nse.get("market") or [{}])[0]).get("percentChange")),
                  "live": spot_ok},
        "most_active": {"ce": ce, "pe": pe,
                        "result": "BUY-CE" if len(ce) < len(pe) else "BUY-PE"},
        "breadth": [["NIFTY 50", _num(n50.get("advances")), _num(n50.get("declines")),
                     _num(n50.get("unchanged"))],
                    ["WHOLE MARKET", _num(nse.get("advances")), _num(nse.get("declines")),
                     _num(nse.get("unchanged"))]],
        "stocks": table(nse.get("stocks"), "symbol", "lastPrice", "pChange", 20),
        "sectors": sectors,
        "global": glob,
        "status": {"market_open": market_open(), "last_tick_age_s": None,
                   "data_quality": "OK" if rows else "NO DATA"},
    }


def structure_payload() -> dict:
    samples = STORE.fetch("oi_samples", filters={"day": today_str()}, order="ts.asc", limit=1000)
    obs = []
    for i, s in enumerate(samples):
        prev = samples[i - 1] if i else {}
        obs.append({"ts": s.get("ts"), "price": s.get("spot"), "oi": s.get("total_oi"),
                    "price_prev": prev.get("spot"), "oi_prev": prev.get("total_oi"),
                    "tf": "30s"})
    return {"as_of": today_str(), "single": structure.analyze(obs, tf="30s"),
            "timeframes": structure.multi_timeframe(obs)}


def bootstrap_payload() -> dict:
    """One payload for all viewers. The writer caches this in app_cache.
    1s bars are capped to the last hour so the cached blob (written every
    cycle) stays small; the full 1s history is fetched on demand from
    /api/bars when the 1S tab is opened."""
    all_tf = (0, 1) + TFS
    snap = snapshot(3)
    bars = {}
    for tf in all_tf:
        v = today_bars(tf)
        if tf == 1:
            v = v[-3600:]
        bars[_tf_key(tf)] = v
    return {"snapshot": snap,
            "bars": bars,
            "rows_by_tf": {_tf_key(tf): today_rows(tf) for tf in all_tf},
            "indicators": {_tf_key(tf): indicators(tf) for tf in all_tf},
            "structure": structure_payload(),
            "static": {k: snap.get(k) for k in ("breadth", "stocks", "sectors", "global")}}
