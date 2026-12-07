from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

from storage.database import Database


class SqliteCache:
    """带 TTL 的本地缓存，避免重复读取同一商品与页面。"""

    def __init__(
        self,
        database: Database,
        ttl_seconds: float = 300.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.database = database
        self.ttl_seconds = ttl_seconds
        self._clock = clock

    def get(self, key: str) -> Any | None:
        now = self._clock()
        rows = self.database.query(
            "SELECT value, expires_at FROM cache WHERE key = ?", (key,)
        )
        if not rows:
            return None
        row = rows[0]
        if row["expires_at"] < now:
            self.delete(key)
            return None
        return json.loads(row["value"])

    def set(self, key: str, value: Any, ttl_seconds: float | None = None) -> None:
        ttl = self.ttl_seconds if ttl_seconds is None else ttl_seconds
        self.database.execute(
            "INSERT INTO cache(key, value, expires_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
            "expires_at = excluded.expires_at",
            (key, json.dumps(value, ensure_ascii=False, default=str), self._clock() + ttl),
        )

    def delete(self, key: str) -> None:
        self.database.execute("DELETE FROM cache WHERE key = ?", (key,))

    def clear_expired(self) -> int:
        cursor = self.database.execute("DELETE FROM cache WHERE expires_at < ?", (self._clock(),))
        return cursor.rowcount
