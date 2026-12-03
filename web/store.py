"""Persistence abstraction: Supabase in production, local JSON for dev.

No fabricated data. All reads are filtered by day by the callers. The backend
uses the service-role key server-side; RLS stays enabled with no anon policies.
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
LOCAL_FILE = ROOT / "data" / "cache" / "cloud_store.json"
TABLES = ("price_bars", "oi_samples", "session_rows", "app_cache")
_KEYS = {"price_bars": ("day", "tf", "ts"), "session_rows": ("day", "tf", "ts"),
         "oi_samples": ("day", "ts"), "app_cache": ("key",)}
_OPS = ("gte.", "gt.", "lte.", "lt.")
_LOCK = threading.Lock()


def _num_or_str(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return str(v)


class Store:
    def __init__(self):
        self.url = os.getenv("SUPABASE_URL", "").rstrip("/")
        self.key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
        self.enabled = bool(self.url and self.key)
        self._local = self._load_local()

    # ---------------- local dev fallback ----------------
    @staticmethod
    def _match(row: dict, key: str, value) -> bool:
        sv = str(value)
        for op in _OPS:
            if sv.startswith(op):
                a, b = _num_or_str(row.get(key)), _num_or_str(sv[len(op):])
                if op == "gt.":
                    return a > b
                if op == "gte.":
                    return a >= b
                if op == "lt.":
                    return a < b
                return a <= b
        return str(row.get(key)) == sv.split(".")[-1]

    def _load_local(self) -> dict:
        try:
            d = json.loads(LOCAL_FILE.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return {t: d.get(t, []) for t in TABLES}
        except Exception:
            pass
        return {t: [] for t in TABLES}

    def _save_local(self) -> None:
        try:
            LOCAL_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = LOCAL_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._local), encoding="utf-8")
            tmp.replace(LOCAL_FILE)
        except Exception:
            pass

    # ---------------- Supabase REST ----------------
    def _headers(self, prefer: str | None = None) -> dict:
        h = {"apikey": self.key, "Authorization": "Bearer " + self.key,
             "Content-Type": "application/json"}
        if prefer:
            h["Prefer"] = prefer
        return h

    def fetch(self, table: str, filters: dict | None = None,
              columns: str = "*", order: str | None = None,
              limit: int | None = None, offset: int = 0) -> list:
        if table not in TABLES:
            return []
        if not self.enabled:
            rows = self._local.get(table, [])
            if filters:
                rows = [r for r in rows
                        if all(self._match(r, k, v) for k, v in filters.items())]
            return list(rows)
        params = {"select": columns}
        for k, v in (filters or {}).items():
            sv = str(v)
            # Values like "gte.2026-12-03T09:15:00" pass their operator through
            # so callers can do incremental (keyed) reads in one small request.
            params[k] = sv if sv.startswith(_OPS) else "eq." + sv
        if order:
            params["order"] = order
        if limit:
            params["limit"] = str(min(int(limit), 1000))
        if offset:
            params["offset"] = str(int(offset))
        try:
            r = requests.get(f"{self.url}/rest/v1/{table}", headers=self._headers(),
                             params=params, timeout=(6, 20))
            if r.ok:
                return r.json()
        except Exception:
            pass
        return []

    def upsert(self, table: str, rows: list) -> bool:
        if not rows or table not in TABLES:
            return False
        if not self.enabled:
            with _LOCK:
                existing = self._local.setdefault(table, [])
                keyf = _KEYS.get(table) or tuple(sorted(rows[0]))
                idx = {}
                for i, r in enumerate(existing):
                    idx[tuple(str(r.get(k)) for k in keyf)] = i
                for row in rows:
                    ik = tuple(str(row.get(k)) for k in keyf)
                    if ik in idx:
                        existing[idx[ik]] = row
                    else:
                        existing.append(row)
                        idx[ik] = len(existing) - 1
                self._save_local()
            return True
        try:
            r = requests.post(f"{self.url}/rest/v1/{table}",
                              headers=self._headers("resolution=merge-duplicates,return=minimal"),
                              json=rows, timeout=(6, 20))
            return r.ok
        except Exception:
            return False

    def delete(self, table: str, filters: dict) -> bool:
        if table not in TABLES or not filters:
            return False
        if not self.enabled:
            with _LOCK:
                rows = self._local.get(table, [])
                self._local[table] = [r for r in rows
                                      if not all(self._match(r, k, v)
                                                 for k, v in filters.items())]
                self._save_local()
            return True
        try:
            params = {}
            for k, v in filters.items():
                sv = str(v)
                params[k] = sv if sv.startswith(_OPS) else "eq." + sv
            r = requests.delete(f"{self.url}/rest/v1/{table}",
                                headers=self._headers(), params=params,
                                timeout=(6, 20))
            return r.ok
        except Exception:
            return False

    # ---------------- key/value app cache ----------------
    def get_cache(self, key: str, default=None):
        rows = self.fetch("app_cache", filters={"key": key}, columns="payload")
        if rows:
            return rows[0].get("payload", default)
        return default

    def set_cache(self, key: str, payload) -> bool:
        row = {"key": key, "payload": payload,
               "updated_at": datetime.now(timezone.utc).isoformat()}
        if not self.enabled:
            with _LOCK:
                rows = self._local.setdefault("app_cache", [])
                for i, r in enumerate(rows):
                    if r.get("key") == key:
                        rows[i] = row
                        break
                else:
                    rows.append(row)
                self._save_local()
            return True
        try:
            r = requests.post(f"{self.url}/rest/v1/app_cache",
                              headers=self._headers("resolution=merge-duplicates,return=minimal"),
                              json=[row], timeout=(6, 20))
            if not r.ok:
                print(f"[store] cache write {key} failed {r.status_code}: {r.text[:200]}", flush=True)
            return r.ok
        except Exception as exc:
            print(f"[store] cache write {key} error: {type(exc).__name__}: {str(exc)[:160]}", flush=True)
            return False


STORE = Store()


def fetch_all(table: str, filters: dict | None = None, order: str | None = None,
              columns: str = "*", max_pages: int = 60,
              max_rows: int | None = None) -> list:
    """Page through Supabase's 1000-row REST cap (no local fallback change)."""
    out, offset = [], 0
    for _ in range(max_pages):
        rows = STORE.fetch(table, filters=filters, columns=columns,
                           order=order, limit=1000, offset=offset)
        out.extend(rows)
        if max_rows is not None and len(out) >= max_rows:
            return out[:max_rows]
        if len(rows) < 1000:
            break
        offset += 1000
    return out
