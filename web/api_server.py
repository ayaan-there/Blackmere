"""Static host + live JSON API for AXIOM BLACKMERE (cloud-safe).

Every value comes from today's real sources via web.core. No Streamlit,
no recorded fallback, no synthetic values.
"""
from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import os
import queue
import struct
import sys
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

import core          # noqa: E402
import tick_feed     # noqa: E402
from store import STORE, fetch_all  # noqa: E402

_SNAP: dict[int, tuple[float, dict]] = {}
_SNAP_TTL = 2
_LOCK = threading.Lock()

# In-process caches published by the writer threads (refresh.py). Serving
# bootstrap/health from RAM instead of re-reading app_cache from Supabase on
# every request is the biggest egress saver (free tier counts REST egress).
_BOOTSTRAP_MEM: tuple[float, dict] | None = None
_WRITER_MEM: dict | None = None


def publish_bootstrap(payload: dict) -> None:
    global _BOOTSTRAP_MEM
    _BOOTSTRAP_MEM = (time.time(), payload)


def publish_writer_status(status: dict) -> None:
    global _WRITER_MEM
    _WRITER_MEM = status


def get_snapshot(tf: int) -> dict:
    now = time.time()
    with _LOCK:
        hit = _SNAP.get(tf)
        if hit and now - hit[0] < _SNAP_TTL:
            return hit[1]
    payload = core.snapshot(tf)
    with _LOCK:
        _SNAP[tf] = (now, payload)
    return payload


def bootstrap_payload():
    global _BOOTSTRAP_MEM
    if _BOOTSTRAP_MEM is not None:
        ts, payload = _BOOTSTRAP_MEM
        if time.time() - ts < 120 and payload.get("snapshot"):
            return payload
    cached = STORE.get_cache("bootstrap")
    if cached and cached.get("snapshot"):
        _BOOTSTRAP_MEM = (time.time(), cached)
        return cached
    payload = core.bootstrap_payload()
    STORE.set_cache("bootstrap", payload)
    _BOOTSTRAP_MEM = (time.time(), payload)
    return payload


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(HERE), **kw)

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _sse(self):
        self._sse_mode = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        q = tick_feed.subscribe()
        try:
            while True:
                try:
                    msg = q.get(timeout=15)
                except queue.Empty:
                    msg = ": keep-alive\n\n"
                self.wfile.write(msg.encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            tick_feed.unsubscribe(q)

    def _ws_ticks(self):
        key = self.headers.get("Sec-WebSocket-Key")
        if not key or "websocket" not in (self.headers.get("Upgrade") or "").lower():
            self.send_error(400, "websocket upgrade required")
            return
        accept = base64.b64encode(hashlib.sha1(
            (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.end_headers()
        q = tick_feed.subscribe_raw()
        try:
            while True:
                try:
                    msg = q.get(timeout=20)
                except queue.Empty:
                    continue
                payload = msg.encode("utf-8")
                n = len(payload)
                if n < 126:
                    head = bytes([0x81, n])
                elif n < 65536:
                    head = bytes([0x81, 126]) + struct.pack("!H", n)
                else:
                    head = bytes([0x81, 127]) + struct.pack("!Q", n)
                self.connection.sendall(head + payload)
        except (OSError, BrokenPipeError, ConnectionResetError):
            pass
        finally:
            tick_feed.unsubscribe(q)

    def _health_obj(self):
        last = tick_feed.latest()
        age = (time.time() - float(last["ts"])) if last.get("ts") else None
        writer = _WRITER_MEM
        if not writer or (writer.get("ts") and time.time() - float(writer["ts"]) > 120):
            writer = STORE.get_cache("writer_status") or writer or {}
        writer_age = (time.time() - float(writer["ts"])) if writer.get("ts") else None
        snap_age = (time.time() - float(writer["snap_ts"])) if writer.get("snap_ts") else None
        return {"ok": True, "market_open": core.market_open(),
                "service_window": core.service_window_open(),
                "tick_age_s": int(age) if age is not None else None,
                "tick_feed": bool(last.get("ltp")),
                "stale": bool(core.market_open() and (age is None or age > 60)),
                "writer_age_s": int(writer_age) if writer_age is not None else None,
                "writer_alive": writer_age is not None and writer_age < 60,
                "snapshot_age_s": int(snap_age) if snap_age is not None else None,
                "subscribers": tick_feed.subscriber_count(),
                "supabase": "connected" if STORE.enabled else "local",
                "source": "TODAY · LIVE" if (last.get("ltp") and core.market_open()) else "NO DATA"}

    def do_HEAD(self):
        # UptimeRobot (and many monitors) use HEAD, not GET.
        if urlparse(self.path).path == "/api/health":
            body = json.dumps(self._health_obj()).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return
        super().do_HEAD()

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/ws/ticks":
            self._ws_ticks()
            return
        if u.path == "/api/ticks":
            self._sse()
            return
        if u.path == "/api/health":
            self._json(self._health_obj())
            return
        if u.path == "/api/indicators":
            q = parse_qs(u.query)
            try:
                tf = int(q.get("tf", ["3"])[0])
            except Exception:
                tf = 3
            if tf not in (0, 1) and tf not in core.TFS:
                tf = 3
            self._json(core.indicators(tf))
            return
        if u.path == "/api/static":
            d = get_snapshot(3)
            self._json({k: d.get(k) for k in ("breadth", "stocks", "sectors", "global")})
            return
        if u.path == "/api/bootstrap":
            self._json(bootstrap_payload())
            return
        if u.path == "/api/structure":
            self._json(core.structure_payload())
            return
        if u.path == "/api/bars":
            q = parse_qs(u.query)
            try:
                tf = int(q.get("tf", ["3"])[0])
            except Exception:
                tf = 3
            tf_key = "1s" if tf == 1 else ("1m" if tf == 0 else str(tf if tf in core.TFS else 3))
            f = {"day": core.today_str(), "tf": tf_key}
            if tf == 1:
                # Egress fix: serve from the in-process 1s mirror (full day)
                # instead of re-downloading 3600 bars per request. Fall back
                # to REST only before the mirror has seeded.
                mirror = core.today_bars(1)
                if mirror:
                    rows = mirror[-3600:]
                else:
                    rows = fetch_all("price_bars", filters=f, order="ts.desc", max_rows=3600)
                    rows.reverse()
                    rows = [{"d": str(r.get("ts", ""))[:10], "t": str(r.get("ts", ""))[11:19],
                             "ts": r.get("ts"), "o": r.get("o"), "h": r.get("h"),
                             "l": r.get("l"), "c": r.get("c")} for r in rows]
            else:
                rows = fetch_all("price_bars", filters=f, order="ts.asc")
            self._json({"tf": tf, "bars": rows})
            return
        if u.path == "/api/snapshot":
            q = parse_qs(u.query)
            try:
                tf = int(q.get("tf", ["3"])[0])
            except Exception:
                tf = 3
            if tf not in (0, 1) and tf not in core.TFS:
                tf = 3
            try:
                self._json(get_snapshot(tf))
            except Exception as exc:
                self._json({"error": f"{type(exc).__name__}: {exc}"}, 503)
            return
        super().do_GET()

    def end_headers(self):
        if not getattr(self, "_sse_mode", False):
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def guess_type(self, path):
        return mimetypes.guess_type(path)[0] or "application/octet-stream"

    def log_message(self, fmt, *args):
        pass


def start(port: int | None = None) -> None:
    port = int(port or os.getenv("PORT", "8502"))
    tick_feed.start()
    print(f"[api] listening on 0.0.0.0:{port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    start(int(sys.argv[1]) if len(sys.argv) > 1 else None)
