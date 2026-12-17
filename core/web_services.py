"""Application services used by the local web interface.

These functions validate and prepare data without depending on Flask request or
response objects. Keeping that boundary makes the rules easier to reuse from
the command line and easier to review independently from HTTP handling.
"""
from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
import threading
from typing import Any

from core.catalog_overview import overview
from core.sqlite_store import SQLiteStore


def catalog_systems(database: Path) -> list[dict[str, str | int]]:
    """Return the fields needed by system selectors in the local interface."""
    entries = SQLiteStore(database).systems()
    return [
        {
            "id": metadata["id"],
            "name": metadata["name"],
            "executions": len(history),
            "system_version": history[-1].system_version if history else "",
        }
        for metadata, history, _ in entries
    ]


def catalog_overview(database: Path, period: str) -> dict[str, Any]:
    """Build aggregate metrics for the requested reporting period."""
    return overview(SQLiteStore(database).systems(), period)


def list_history(database: Path, system_id: str) -> list[dict[str, Any]]:
    """Return searchable execution summaries for one system."""
    _, entries, _ = SQLiteStore(database).load(system_id)
    return [
        {
            "index": index,
            "execution_id": entry.execution_id,
            "timestamp": entry.timestamp,
            "version": entry.version,
            "system_version": entry.system_version,
            "total": entry.total,
            "passed": entry.passed,
            "failed": entry.failed,
            "skipped": entry.skipped,
            "pass_rate": entry.pass_rate,
        }
        for index, entry in enumerate(entries)
    ]


def remove_history(database: Path, system_id: str, execution_id: str) -> None:
    """Remove an execution and its stored artifacts when present."""
    SQLiteStore(database).remove_execution(system_id, execution_id)


class ReportCache:
    """In-memory cache of rendered system reports.

    An entry is reused while the system's fingerprint is unchanged and it is
    younger than ``ttl`` seconds; the TTL keeps relative values such as "days
    since the last run" fresh. Least recently used entries are dropped when
    the total size passes ``max_bytes``.
    """

    def __init__(self, ttl: float = 600, max_bytes: int = 100 * 1024 * 1024) -> None:
        self.ttl = ttl
        self.max_bytes = max_bytes
        self._entries: "OrderedDict[str, tuple[str, float, str]]" = OrderedDict()
        self._lock = threading.Lock()

    def get(self, system_id: str, fingerprint: str, now: float) -> str | None:
        with self._lock:
            entry = self._entries.get(system_id)
            if entry is None:
                return None
            cached_fingerprint, created, html = entry
            if cached_fingerprint != fingerprint or now - created > self.ttl:
                self._entries.pop(system_id, None)
                return None
            self._entries.move_to_end(system_id)
            return html

    def put(self, system_id: str, fingerprint: str, now: float, html: str) -> None:
        size = len(html.encode("utf-8"))
        if size > self.max_bytes:
            return
        with self._lock:
            self._entries[system_id] = (fingerprint, now, html)
            self._entries.move_to_end(system_id)
            total = sum(len(item[2]) for item in self._entries.values())
            while total > self.max_bytes and len(self._entries) > 1:
                _, (_, _, dropped) = self._entries.popitem(last=False)
                total -= len(dropped)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
