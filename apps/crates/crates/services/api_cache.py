"""Thread-safe SQLite WAL cache matching _tools/dj_common.ApiCache."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any


class ApiCache:
    """SQLite WAL key-value cache shared across CLI tools and crates web workers."""

    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, timeout=15.0, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=15000")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS cache (
                namespace TEXT NOT NULL,
                key TEXT NOT NULL,
                value_json TEXT NOT NULL,
                ok INTEGER NOT NULL DEFAULT 1,
                fetched_at INTEGER NOT NULL,
                PRIMARY KEY (namespace, key)
            )
            """
        )
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_cache_ns_ok ON cache(namespace, ok, fetched_at)")
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None  # type: ignore[assignment]

    def __enter__(self) -> "ApiCache":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def get(self, namespace: str, key: str, max_age_sec: int | None = None) -> tuple[bool, Any]:
        with self._lock:
            row = self._conn.execute(
                "SELECT value_json, ok, fetched_at FROM cache WHERE namespace=? AND key=?",
                (namespace, key),
            ).fetchone()
        if row is None:
            return False, None
        value_json, _ok, fetched_at = row
        if max_age_sec is not None and (int(time.time()) - int(fetched_at)) > int(max_age_sec):
            return False, None
        try:
            return True, json.loads(value_json)
        except Exception:
            return False, None

    def get_value(self, namespace: str, key: str, default: Any = None, max_age_sec: int | None = None) -> Any:
        hit, val = self.get(namespace, key, max_age_sec=max_age_sec)
        return val if hit else default

    def set(self, namespace: str, key: str, value: Any, ok: bool = True) -> None:
        payload = json.dumps(value, ensure_ascii=False)
        now_ts = int(time.time())
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO cache (namespace, key, value_json, ok, fetched_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(namespace, key) DO UPDATE SET
                    value_json=excluded.value_json,
                    ok=excluded.ok,
                    fetched_at=excluded.fetched_at
                """,
                (namespace, key, payload, 1 if ok else 0, now_ts),
            )
            self._conn.commit()

    def delete(self, namespace: str, key: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM cache WHERE namespace=? AND key=?", (namespace, key))
            self._conn.commit()

    def prune_expired(self, namespace: str | None = None, fail_ttl_sec: int = 7 * 86400) -> int:
        cutoff = int(time.time()) - int(fail_ttl_sec)
        with self._lock:
            if namespace:
                cur = self._conn.execute(
                    "DELETE FROM cache WHERE namespace=? AND ok=0 AND fetched_at<?",
                    (namespace, cutoff),
                )
            else:
                cur = self._conn.execute(
                    "DELETE FROM cache WHERE ok=0 AND fetched_at<?",
                    (cutoff,),
                )
            self._conn.commit()
            return int(cur.rowcount or 0)
