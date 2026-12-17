"""Aggregate comparable execution metrics across catalog systems."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone, tzinfo
import os
from typing import Any, Iterable

from core.quality_insights import application_indicators
from models import HistoryEntry


PERIODS = {"30": 30, "90": 90, "365": 365, "all": None}
GRANULARITIES = ("day", "week", "month")
DEFAULT_TIMEZONE = "America/Sao_Paulo"
_COUNT_FIELDS = ("total", "passed", "failed", "skipped")


def display_timezone() -> tzinfo:
    """Timezone used to decide which calendar day an execution belongs to."""
    name = os.environ.get("ROBOT_REPORT_TIMEZONE", DEFAULT_TIMEZONE)
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name)
    except Exception:  # zoneinfo/tzdata ausente ou nome inválido
        return timezone.utc


def _bucket(day: date, granularity: str) -> date:
    if granularity == "week":
        return day - timedelta(days=day.weekday())
    if granularity == "month":
        return day.replace(day=1)
    return day


def parse_iso_date(value: str | None) -> date | None:
    """Parse a strict YYYY-MM-DD date string or raise ValueError."""
    if not value:
        return None
    cleaned = value.strip()
    if len(cleaned) != 10:
        raise ValueError("Use o formato de data AAAA-MM-DD.")
    try:
        return date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValueError("Use o formato de data AAAA-MM-DD.") from exc


def _empty_metrics() -> dict[str, int]:
    """Create a fresh daily bucket; each date and system needs its own values."""
    return {"total": 0, "passed": 0, "failed": 0, "skipped": 0, "executions": 0,
            "elapsed_s": 0.0}


def _pass_rate(metrics: dict[str, int]) -> float:
    total = metrics["total"]
    return round(100 * metrics["passed"] / total, 1) if total else 0


def _execution_day(timestamp: str, zone: tzinfo | None = None) -> date | None:
    """Calendar day of an execution in the display timezone.

    Timestamps stored with an offset (UTC) are converted; naive legacy values
    are already local time and keep their date.
    """
    try:
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(zone or display_timezone())
    return parsed.date()


def _daily_points(days: dict[str, dict[str, int]]) -> list[dict[str, Any]]:
    points = []
    for day, metrics in sorted(days.items()):
        executions = metrics["executions"]
        points.append({
            "date": day,
            **metrics,
            "elapsed_s": round(metrics["elapsed_s"], 1),
            "avg_elapsed_s": round(metrics["elapsed_s"] / executions, 1) if executions else 0,
            "pass_rate": _pass_rate(metrics),
        })
    return points


def overview(
    systems: Iterable[tuple[dict[str, Any], list[HistoryEntry], Any]],
    period: str = "30",
    now: datetime | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    system_version: str | None = None,
    granularity: str = "day",
) -> dict[str, Any]:
    """Build summary metrics and daily approval trends for a selected period.

    The summary cards always use each system's latest execution (within the
    selected version filter when provided). The trend includes valid timestamps
    inside the selected period or custom date range.
    """
    if period != "custom" and period not in PERIODS:
        raise ValueError("Período inválido.")
    if granularity not in GRANULARITIES:
        raise ValueError("Agrupamento inválido; use day, week ou month.")
    zone = display_timezone()

    parsed_start = parse_iso_date(start_date)
    parsed_end = parse_iso_date(end_date)
    if parsed_start and parsed_end and parsed_start > parsed_end:
        raise ValueError("A data inicial não pode ser posterior à data final.")

    version_filter = (system_version or "").strip().lower()
    system_entries = list(systems)
    reference = now or datetime.now(timezone.utc)
    today = reference.astimezone(zone).date()
    if period == "custom":
        cutoff = parsed_start
        upper_bound = parsed_end
    else:
        days_back = PERIODS[period]
        cutoff = parsed_start or (today - timedelta(days=days_back - 1) if days_back else None)
        upper_bound = parsed_end or (today if days_back else None)

    applications = []
    daily: dict[str, dict[str, int]] = defaultdict(_empty_metrics)
    system_daily: dict[str, dict[str, dict[str, int]]] = defaultdict(
        lambda: defaultdict(_empty_metrics)
    )
    latest_totals = {field: 0 for field in _COUNT_FIELDS}
    # Inventário: último total conhecido de cada sistema em cada bucket.
    inventory_points: dict[str, dict[str, int]] = defaultdict(dict)

    for metadata, history, _ in system_entries:
        if not history:
            continue

        version_history = (
            [entry for entry in history if version_filter in str(entry.system_version or "").lower()]
            if version_filter
            else history
        )
        if not version_history:
            continue

        latest = version_history[-1]
        application = {
            "id": metadata["id"],
            "name": metadata["name"],
            "executions": len(version_history),
            "timestamp": latest.timestamp,
            "system_version": latest.system_version,
        }
        for field in _COUNT_FIELDS:
            application[field] = getattr(latest, field)
            latest_totals[field] += application[field]
        application["pass_rate"] = _pass_rate(application)
        application.update(application_indicators(metadata, version_history, now=reference))
        applications.append(application)

        for entry in version_history:
            day = _execution_day(entry.timestamp, zone)
            if day is None:
                continue
            if upper_bound and day > upper_bound:
                continue
            bucket_key = _bucket(day, granularity).isoformat()
            if cutoff and day < cutoff:
                # Execuções anteriores ao período só definem o inventário inicial.
                inventory_points[metadata["id"]]["__before__"] = entry.total
                continue
            inventory_points[metadata["id"]][bucket_key] = entry.total

            day_key = bucket_key
            aggregate_point = daily[day_key]
            system_point = system_daily[metadata["id"]][day_key]
            for field in _COUNT_FIELDS:
                count = getattr(entry, field)
                aggregate_point[field] += count
                system_point[field] += count
            aggregate_point["executions"] += 1
            system_point["executions"] += 1
            aggregate_point["elapsed_s"] += entry.elapsed_s
            system_point["elapsed_s"] += entry.elapsed_s

    history_trend = []
    for metadata, _, _ in system_entries:
        points = system_daily.get(metadata["id"], {})
        if points:
            history_trend.append({
                "id": metadata["id"],
                "name": metadata["name"],
                "trend": _daily_points(points),
            })

    inventory = []
    buckets = sorted({key for points in inventory_points.values() for key in points
                      if key != "__before__"})
    last_known = {system_id: points.get("__before__")
                  for system_id, points in inventory_points.items()}
    for key in buckets:
        for system_id, points in inventory_points.items():
            if key in points:
                last_known[system_id] = points[key]
        known = [value for value in last_known.values() if value is not None]
        inventory.append({"date": key, "tests": sum(known), "systems": len(known)})

    health_counts: dict[str, int] = defaultdict(int)
    for application in applications:
        health_counts[application["health"]["status"]] += 1
    effective_totals = {
        field: sum(application["effective"][field] for application in applications)
        for field in ("total", "passed", "failed", "skipped", "quarantined")
    }
    targets = [application for application in applications if application["automation_target"]]
    indicators = {
        "health": dict(health_counts),
        "stale_systems": health_counts.get("stale", 0),
        "effective": {**effective_totals, "pass_rate": _pass_rate(effective_totals)},
        "flaky_tests": sum(application["flaky_count"] for application in applications),
        "regressions": sum(application["regressions"] for application in applications),
        "quarantined_tests": effective_totals["quarantined"],
        "tests_growth": (inventory[-1]["tests"] - inventory[0]["tests"]) if inventory else 0,
        "coverage": {
            "systems": len(targets),
            "automated": sum(application["total"] for application in targets),
            "target": sum(int(application["automation_target"]) for application in targets),
        },
    }
    if indicators["coverage"]["target"]:
        indicators["coverage"]["pct"] = round(
            100 * indicators["coverage"]["automated"] / indicators["coverage"]["target"], 1
        )

    return {
        "period": period,
        "granularity": granularity,
        "filters": {
            "start_date": parsed_start.isoformat() if parsed_start else None,
            "end_date": parsed_end.isoformat() if parsed_end else None,
            "version": (system_version or "").strip() or None,
        },
        "applications": applications,
        "latest": {**latest_totals, "pass_rate": _pass_rate(latest_totals)},
        "trend": _daily_points(daily),
        "history_trend": history_trend,
        "inventory": inventory,
        "indicators": indicators,
    }
