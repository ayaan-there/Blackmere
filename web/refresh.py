"""Per-source refresh clocks: OI samples and today's session rows."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone

import api_server
import core
import data_loader
import index_feed
import tick_feed

from store import STORE

IST = timezone(timedelta(hours=5, minutes=30))
_last_oi = 0.0


def _nearest_oi(samples: list, stamp: str) -> dict:
    prior = [s for s in samples if str(s.get("ts", "")) <= stamp]
    return (prior[-1] if prior else (samples[-1] if samples else {}))


def _oi_loop():
    global _last_oi
    while True:
        now = time.time()
        if core.market_open() and not core.PREVIEW_DAY and now - _last_oi >= 30:
            _last_oi = now
            try:
                spot = core.live_spot()
                chain = core.angel_oi()
                if spot and chain is not None and not chain.empty:
                    call = float(chain[chain.side == "CE"].oi.sum())
                    put = float(chain[chain.side == "PE"].oi.sum())
                    stamp = datetime.now(IST).replace(second=0, microsecond=0).isoformat()
                    STORE.upsert("oi_samples", [{
                        "day": core.today_str(), "ts": stamp, "spot": float(spot),
                        "call_oi": call, "put_oi": put, "total_oi": call + put}])
                    core.invalidate_oi()
                    print(f"[refresh] OI sample {stamp[11:16]} call={call:.0f} put={put:.0f}", flush=True)
            except Exception as exc:
                print(f"[refresh] oi failed: {type(exc).__name__}", flush=True)
        time.sleep(5)


def _rows_loop():
    while True:
        if core.market_open() and not core.PREVIEW_DAY:
            try:
                _rows_cycle()
            except Exception as exc:
                print(f"[refresh] rows failed: {type(exc).__name__}", flush=True)
        time.sleep(10)


# ---- futures LTP as-of timeline + write-diff state ------------------------
# The futures LTP is a *spot-time* value: stamping today's current futures
# price into every historical row (the old behaviour) rewrote the whole FUT
# column every cycle. We now keep a minute-resolution sample timeline and
# give each row the price as of that row's timestamp. Rows/bars are diffed
# against what we already wrote so only real changes are uploaded.
_ROW_FIELDS = ("ts", "close", "future", "vwap", "fut_vwap", "call", "put",
               "diff", "pcr", "state", "state_c", "sig", "oi_as_of")
_BAR_FIELDS = ("ts", "o", "h", "l", "c")
_FUT_SAMPLES: list = []
_FUT_LOADED = False
_FUT_SAVED = 0.0
_WRITTEN_ROWS: dict = {}
_WRITTEN_BARS: dict = {}
_SEEDED_DAY = ""


def _norm_val(v):
    try:
        return str(round(float(v), 4))
    except (TypeError, ValueError):
        return str(v)


def _sig(d: dict, fields) -> tuple:
    return tuple((k, _norm_val(d.get(k))) for k in fields)


def _seed_written():
    global _SEEDED_DAY
    day = core.today_str()
    if _SEEDED_DAY == day:
        return
    _SEEDED_DAY = day
    _WRITTEN_ROWS.clear()
    _WRITTEN_BARS.clear()
    for tf_key in ("1s", "1m") + tuple(str(t) for t in core.TFS):
        try:
            for r in STORE.fetch("session_rows", filters={"day": day, "tf": tf_key}):
                _WRITTEN_ROWS[(tf_key, str(r.get("ts", "")))] = (
                    _sig(r, _ROW_FIELDS), float(r.get("future") or 0.0))
            for r in STORE.fetch("price_bars", filters={"day": day, "tf": tf_key}):
                _WRITTEN_BARS[(tf_key, str(r.get("ts", "")))] = _sig(r, _BAR_FIELDS)
        except Exception:
            pass


def _load_fut_samples():
    global _FUT_SAMPLES, _FUT_LOADED
    if _FUT_LOADED:
        return
    _FUT_LOADED = True
    try:
        _FUT_SAMPLES = [[str(a), float(b)] for a, b in
                        (STORE.get_cache("fut_samples") or [])]
    except Exception:
        _FUT_SAMPLES = []


def _record_fut(fut):
    global _FUT_SAVED
    if not fut:
        return
    stamp = datetime.now(IST).replace(second=0, microsecond=0).isoformat()
    if _FUT_SAMPLES and _FUT_SAMPLES[-1][0] == stamp:
        _FUT_SAMPLES[-1][1] = float(fut)          # refresh current minute
    else:
        _FUT_SAMPLES.append([stamp, float(fut)])
        if len(_FUT_SAMPLES) > 3000:
            del _FUT_SAMPLES[:len(_FUT_SAMPLES) - 3000]
    if time.time() - _FUT_SAVED >= 60:            # persist once a minute
        _FUT_SAVED = time.time()
        STORE.set_cache("fut_samples", _FUT_SAMPLES)


def _fut_for(stamp: str, tf_key: str) -> float:
    """Futures price as of `stamp`. Historical rows keep their recorded
    value; only rows at/after a sample get that sample's price."""
    for ts, v in reversed(_FUT_SAMPLES):
        if ts <= stamp:
            return float(v)
    ent = _WRITTEN_ROWS.get((tf_key, stamp))
    if ent and ent[1]:
        return float(ent[1])
    return 0.0


_PURGED_DAY = ""
_BACKFILL_STATE = ""


def _purge_tf_rows():
    """Once-per-day repair: the pre-fix writer left walking-label trail rows
    (partial-bucket snapshots) under 3/5/9/15. They carry no information the
    real 1s/1m data lacks, so they are deleted and rebuilt from it."""
    global _PURGED_DAY
    day = core.today_str()
    if _PURGED_DAY == day or not core.market_open() or core.PREVIEW_DAY:
        return
    _PURGED_DAY = day
    for tf_key in tuple(str(t) for t in core.TFS):
        STORE.delete("price_bars", {"day": day, "tf": tf_key})
        STORE.delete("session_rows", {"day": day, "tf": tf_key})
        for k in [k for k in list(_WRITTEN_BARS) if k[0] == tf_key]:
            _WRITTEN_BARS.pop(k, None)
        for k in [k for k in list(_WRITTEN_ROWS) if k[0] == tf_key]:
            _WRITTEN_ROWS.pop(k, None)
    core.invalidate_rows()
    print(f"[refresh] purged trail rows for {day} (tf 3/5/9/15)", flush=True)


def _backfill_1m():
    """When the service wakes after the open (Render spin-down), the tick
    feed only captures from wake time. Fill the gap with REAL Angel One
    one-minute candles so charts start at 08:45, not at wake time."""
    global _BACKFILL_STATE
    if _BACKFILL_STATE or not core.market_open() or core.PREVIEW_DAY:
        return
    ones = core.sync_ones()
    if not ones:
        return
    _BACKFILL_STATE = "done"
    first = str(ones[0]["ts"])[11:16]
    if first <= "08:46":
        return                                   # captured from the open
    try:
        candles = data_loader.fetch_today_1m_candles()
    except Exception:
        candles = None
    if not candles:
        print("[refresh] wake-up backfill: no 1m candles available", flush=True)
        return
    existing = {str(b.get("ts")) for b in core.m1_bars()}
    new = [c for c in candles if c["ts"] not in existing]
    if new:
        STORE.upsert("price_bars", new)
        core.invalidate_m1()
    print(f"[refresh] backfilled {len(new)} 1m candles (wake was {first})", flush=True)


def _diff_rows(tf_key: str, rows: list) -> int:
    changed = []
    for row in rows:
        k = (tf_key, str(row["ts"]))
        sig = _sig(row, _ROW_FIELDS)
        prev = _WRITTEN_ROWS.get(k)
        if prev and prev[0] == sig:
            continue
        _WRITTEN_ROWS[k] = (sig, float(row.get("future") or 0.0))
        changed.append(row)
    if changed:
        STORE.upsert("session_rows", changed)
    return len(changed)


def _diff_bars(tf_key: str, bars: list) -> int:
    changed = []
    for b in bars:
        k = (tf_key, str(b["ts"]))
        sig = _sig(b, _BAR_FIELDS)
        if _WRITTEN_BARS.get(k) == sig:
            continue
        _WRITTEN_BARS[k] = sig
        changed.append(b)
    if changed:
        STORE.upsert("price_bars", changed)
    return len(changed)


def _rows_cycle():
    _purge_tf_rows()
    _seed_written()
    _load_fut_samples()
    _backfill_1m()
    fut = data_loader.fetch_futures_ltp()
    _record_fut(fut)
    core.sync_ones()
    samples = core.oi_samples()
    day = core.today_str()
    m1 = core.m1_bars()

    # 1S flow rows are sampled at the OI cadence (30s). Price comes from the
    # real OI-sample spot, VWAP from real 1m bars up to that timestamp, FUT
    # from the sample timeline as of the row's minute. No invented rows.
    rows, cum, n, ptr = [], 0.0, 0, 0
    for s in samples:
        stamp = str(s.get("ts", ""))
        while ptr < len(m1) and str(m1[ptr].get("ts", "")) <= stamp:
            b = m1[ptr]
            cum += (float(b["h"]) + float(b["l"]) + float(b["c"])) / 3
            n += 1
            ptr += 1
        close = float(s.get("spot") or 0)
        vwap = cum / n if n else close
        call = float(s.get("call_oi") or 0)
        put = float(s.get("put_oi") or 0)
        pcr = put / call if call else 0.0
        prev = rows[-1] if rows else None
        state, state_c = "FLAT", "n"
        if prev:
            dp, do = close - prev["close"], (call + put) - (prev["call"] + prev["put"])
            if dp > 0 and do > 0: state, state_c = "LONG BLD", "g"
            elif dp < 0 and do > 0: state, state_c = "SHORT BLD", "r"
            elif dp > 0 and do < 0: state, state_c = "SHORT COV", "y"
            elif dp < 0 and do < 0: state, state_c = "LONG UNW", "n"
        f = _fut_for(stamp, "1s")
        rows.append({"day": day, "tf": "1s", "ts": stamp,
                     "close": close, "future": f,
                     "vwap": vwap, "fut_vwap": f - vwap if f else 0.0,
                     "call": call, "put": put, "diff": put - call, "pcr": pcr,
                     "state": state, "state_c": state_c,
                     "sig": "BUY" if pcr > 1 else "SELL", "oi_as_of": stamp})
    _diff_rows("1s", rows)

    # All higher timeframes are bucketed from the 1m timeline (closed bars
    # incl. backfill + the live minute from the 1s mirror). Buckets carry
    # their START stamp: it never moves while the bucket forms, so one row
    # per bucket is written and live ticks merge into the open candle.
    src1m = core.m1_series()
    if not src1m:
        return
    for tf in (0,) + core.TFS:
        tf_key = "1m" if tf == 0 else str(tf)
        mins = 1 if tf == 0 else tf
        groups = core._bucket_1s(src1m, mins)
        bars = [{"day": day, "tf": tf_key,
                 "ts": day + "T" + core._bucket_start(g[0]["t"], mins) + ":00+05:30",
                 "o": float(g[0]["o"]), "h": max(float(x["h"]) for x in g),
                 "l": min(float(x["l"]) for x in g),
                 "c": float(g[-1]["c"])} for g in groups]
        _diff_bars(tf_key, bars)
        srows = []
        for grp in groups:
            stamp = day + "T" + core._bucket_start(grp[0]["t"], mins) + ":00+05:30"
            close = float(grp[-1]["c"])
            vals = [(float(b["h"]) + float(b["l"]) + float(b["c"])) / 3 for b in grp]
            vwap = sum(vals) / len(vals)
            s = _nearest_oi(samples, stamp)
            call = float(s.get("call_oi") or 0)
            put = float(s.get("put_oi") or 0)
            pcr = put / call if call else 0.0
            prev = srows[-1] if srows else None
            state, state_c = "FLAT", "n"
            if prev:
                dp = close - prev["close"]
                do = (call + put) - (prev["call"] + prev["put"])
                if dp > 0 and do > 0:
                    state, state_c = "LONG BLD", "g"
                elif dp < 0 and do > 0:
                    state, state_c = "SHORT BLD", "r"
                elif dp > 0 and do < 0:
                    state, state_c = "SHORT COV", "y"
                elif dp < 0 and do < 0:
                    state, state_c = "LONG UNW", "n"
            f = _fut_for(stamp, tf_key)
            srows.append({"day": day, "tf": tf_key, "ts": stamp,
                          "close": close, "future": f,
                          "vwap": vwap, "fut_vwap": f - vwap if f else 0.0,
                          "call": call, "put": put, "diff": put - call, "pcr": pcr,
                          "state": state, "state_c": state_c,
                          "sig": "BUY" if pcr > 1 else "SELL",
                          "oi_as_of": str(s.get("ts", ""))})
        _diff_rows(tf_key, srows)
    core.invalidate_rows()
    core.invalidate_m1()


def _snapshot_loop():
    """Precompute one payload for all viewers; never per-request.
    30s cadence: the bootstrap blob is large and viewers also receive
    live ticks via SSE/WS between rebuilds."""
    while True:
        time.sleep(30)
        if not core.service_window_open():
            continue
        try:
            payload = core.bootstrap_payload()
            api_server.publish_bootstrap(payload)
            STORE.set_cache("bootstrap", payload)
            now = time.time()
            status = {"ts": now, "snap_ts": now,
                      "market_open": core.market_open(), "tick_age_s": _tick_age()}
            api_server.publish_writer_status(status)
            STORE.set_cache("writer_status", status)
        except Exception as exc:
            print(f"[refresh] snapshot failed: {type(exc).__name__}", flush=True)


def _tick_age():
    last = tick_feed.latest()
    return int(time.time() - float(last["ts"])) if last.get("ts") else None


def _watchdog_loop():
    while True:
        time.sleep(20)
        if not core.service_window_open():
            continue
        try:
            age = _tick_age()
            if core.market_open() and (age is None or age > 60):
                print(f"[watchdog] stale feed ({age}s) - reconnecting", flush=True)
                index_feed.force_reconnect()
        except Exception:
            pass


def start():
    threading.Thread(target=_snapshot_loop, daemon=True, name="snapshot-writer").start()
    threading.Thread(target=_watchdog_loop, daemon=True, name="feed-watchdog").start()
    threading.Thread(target=_oi_loop, daemon=True, name="oi-refresh").start()
    threading.Thread(target=_rows_loop, daemon=True, name="rows-refresh").start()
