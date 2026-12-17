"""Quality indicators derived from the stored execution history.

Everything here is pure computation over ``HistoryEntry`` lists: no SQLite,
no Flask. The catalog overview, the public API and the HTML report share these
rules so that a system's health means the same thing everywhere.
"""
from __future__ import annotations

from datetime import datetime, timezone
import os
import re
from statistics import median
from typing import Any, Iterable

from core.history_manager import HistoryManager
from models import HistoryEntry

HEALTH_LABELS = {
    "healthy": "Saudável",
    "warning": "Atenção",
    "critical": "Crítico",
    "stale": "Sem execução recente",
}
DEFAULT_STALE_DAYS = 7
DEFAULT_WARNING_RATE = 95.0
DEFAULT_CRITICAL_RATE = 80.0
DEFAULT_CRITICAL_TAGS = ("critical", "smoke")
PASS_RATE_DROP_WARNING = 5.0
_SLOWER_MIN_SECONDS = 1.0
_SLOWER_MIN_RATIO = 0.2


def _env_number(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, default))
    except ValueError:
        return default
    return value if value >= 0 else default


def health_thresholds() -> dict[str, float]:
    """Thresholds configurable per deployment through environment variables."""
    return {
        "stale_days": _env_number("ROBOT_REPORT_STALE_DAYS", DEFAULT_STALE_DAYS),
        "warning_rate": _env_number("ROBOT_REPORT_HEALTH_WARNING", DEFAULT_WARNING_RATE),
        "critical_rate": _env_number("ROBOT_REPORT_HEALTH_CRITICAL", DEFAULT_CRITICAL_RATE),
    }


def critical_tags() -> set[str]:
    raw = os.environ.get("ROBOT_REPORT_CRITICAL_TAGS")
    values = raw.split(",") if raw is not None else DEFAULT_CRITICAL_TAGS
    return {value.strip().lower() for value in values if value.strip()}


def parse_timestamp(value: str | None) -> datetime | None:
    """Parse a stored ISO timestamp; naive values are treated as UTC."""
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _status_map(entry: HistoryEntry) -> dict[str, dict[str, Any]]:
    return {str(test.get("stable_id", "")): test for test in entry.tests if test.get("stable_id")}


def effective_counts(entry: HistoryEntry, quarantine: Iterable[str] = ()) -> dict[str, Any]:
    """Counts for the execution with quarantined tests left out.

    Quarantined tests stay visible elsewhere, but they no longer distort the
    approval rate that management reads.
    """
    excluded = set(quarantine)
    if not excluded or not entry.tests:
        return {
            "total": entry.total,
            "passed": entry.passed,
            "failed": entry.failed,
            "skipped": entry.skipped,
            "quarantined": 0,
            "pass_rate": round(entry.pass_rate, 1),
        }
    kept = [test for test in entry.tests if str(test.get("stable_id")) not in excluded]
    counts = {
        "total": len(kept),
        "passed": sum(1 for test in kept if test.get("status") == "PASS"),
        "failed": sum(1 for test in kept if test.get("status") == "FAIL"),
        "skipped": sum(1 for test in kept if test.get("status") == "SKIP"),
        "quarantined": len(entry.tests) - len(kept),
    }
    counts["pass_rate"] = round(100 * counts["passed"] / counts["total"], 1) if counts["total"] else 0.0
    return counts


def inventory_delta(previous: HistoryEntry | None, latest: HistoryEntry) -> dict[str, Any]:
    """Tests added to or removed from the suite since the previous execution."""
    latest_ids = set(_status_map(latest))
    previous_ids = set(_status_map(previous)) if previous else set()
    if previous is None or not previous.tests or not latest.tests:
        return {"added": [], "removed": [], "added_count": 0, "removed_count": 0,
                "total_delta": latest.total - (previous.total if previous else latest.total)}
    names = {**{sid: t for sid, t in _status_map(previous).items()}, **_status_map(latest)}
    added = sorted(latest_ids - previous_ids)
    removed = sorted(previous_ids - latest_ids)

    def describe(ids: list[str]) -> list[dict[str, str]]:
        return [{"stable_id": sid, "test_name": str(names[sid].get("test_name", sid)),
                 "suite_name": str(names[sid].get("suite_name", ""))} for sid in ids]

    return {
        "added": describe(added)[:50],
        "removed": describe(removed)[:50],
        "added_count": len(added),
        "removed_count": len(removed),
        "total_delta": latest.total - previous.total,
    }


def mean_time_to_repair(history: list[HistoryEntry], now: datetime | None = None) -> dict[str, Any]:
    """How long tests stay red: closed failure episodes and still-open ones.

    An episode starts at the first FAIL and closes at the next PASS of the same
    test. SKIP or absence does not close it.
    """
    open_since: dict[str, datetime] = {}
    durations: list[float] = []
    for entry in history:
        when = parse_timestamp(entry.timestamp)
        if when is None:
            continue
        for sid, test in _status_map(entry).items():
            status = test.get("status")
            if status == "FAIL" and sid not in open_since:
                open_since[sid] = when
            elif status == "PASS" and sid in open_since:
                durations.append((when - open_since.pop(sid)).total_seconds() / 3600)
    reference = now or datetime.now(timezone.utc)
    open_ages = [(reference - start).total_seconds() / 86400 for start in open_since.values()]
    return {
        "episodes": len(durations),
        "mean_hours": round(sum(durations) / len(durations), 1) if durations else None,
        "median_hours": round(median(durations), 1) if durations else None,
        "open_failures": len(open_since),
        "oldest_open_days": round(max(open_ages), 1) if open_ages else None,
    }


_SIGNATURE_RULES = (
    (re.compile(r"'[^']*'|\"[^\"]*\""), "'…'"),
    (re.compile(r"\b[0-9a-f]{8,}\b", re.IGNORECASE), "#"),
    (re.compile(r"\d+(?:[.,]\d+)*"), "N"),
    (re.compile(r"\s+"), " "),
)


def failure_signature(message: str) -> str:
    """Normalise a failure message so the same error in N tests groups together."""
    first_line = next((line for line in str(message).splitlines() if line.strip()), "")
    signature = first_line.strip()
    for pattern, replacement in _SIGNATURE_RULES:
        signature = pattern.sub(replacement, signature)
    signature = signature.strip()
    return (signature[:160] + "…") if len(signature) > 160 else (signature or "Sem mensagem de erro")


def failure_signatures(entry: HistoryEntry, limit: int = 10) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for test in entry.tests:
        if test.get("status") != "FAIL":
            continue
        signature = failure_signature(str(test.get("message", "")))
        group = groups.setdefault(signature, {"signature": signature, "count": 0, "tests": [],
                                              "example": str(test.get("message", ""))[:500]})
        group["count"] += 1
        group["tests"].append({"stable_id": test.get("stable_id"), "test_name": test.get("test_name"),
                               "suite_name": test.get("suite_name")})
    ordered = sorted(groups.values(), key=lambda item: (-item["count"], item["signature"]))
    return ordered[:limit]


def tag_stats(entry: HistoryEntry) -> list[dict[str, Any]]:
    stats: dict[str, dict[str, Any]] = {}
    for test in entry.tests:
        for tag in test.get("tags") or []:
            item = stats.setdefault(str(tag), {"tag": str(tag), "total": 0, "passed": 0,
                                               "failed": 0, "skipped": 0})
            item["total"] += 1
            status = test.get("status")
            if status == "PASS":
                item["passed"] += 1
            elif status == "FAIL":
                item["failed"] += 1
            elif status == "SKIP":
                item["skipped"] += 1
    for item in stats.values():
        item["pass_rate"] = round(100 * item["passed"] / item["total"], 1) if item["total"] else 0.0
        item["critical"] = item["tag"].lower() in critical_tags()
    return sorted(stats.values(), key=lambda item: (not item["critical"], -item["failed"], item["tag"]))


def critical_summary(tags: list[dict[str, Any]]) -> dict[str, Any] | None:
    critical = [item for item in tags if item["critical"]]
    if not critical:
        return None
    total = sum(item["total"] for item in critical)
    passed = sum(item["passed"] for item in critical)
    return {
        "tags": [item["tag"] for item in critical],
        "total": total,
        "passed": passed,
        "failed": sum(item["failed"] for item in critical),
        "pass_rate": round(100 * passed / total, 1) if total else 0.0,
    }


def compare_executions(base: HistoryEntry, target: HistoryEntry) -> dict[str, Any]:
    """Test-level differences between two executions of the same system."""
    base_tests = _status_map(base)
    target_tests = _status_map(target)

    def item(sid: str, source: dict[str, Any], **extra: Any) -> dict[str, Any]:
        return {"stable_id": sid, "test_name": source.get("test_name", sid),
                "suite_name": source.get("suite_name", ""), **extra}

    result: dict[str, list[dict[str, Any]]] = {
        "new_failures": [], "fixed": [], "still_failing": [], "added": [], "removed": [],
        "slower": [], "faster": [],
    }
    for sid, test in target_tests.items():
        status = test.get("status")
        previous = base_tests.get(sid)
        if previous is None:
            result["added"].append(item(sid, test, status=status))
            continue
        old_status = previous.get("status")
        if status == "FAIL" and old_status != "FAIL":
            result["new_failures"].append(item(sid, test, previous_status=old_status,
                                               message=str(test.get("message", ""))[:500]))
        elif status == "FAIL":
            result["still_failing"].append(item(sid, test, message=str(test.get("message", ""))[:500]))
        elif status == "PASS" and old_status == "FAIL":
            result["fixed"].append(item(sid, test))
        old_elapsed = float(previous.get("elapsed_s") or 0)
        new_elapsed = float(test.get("elapsed_s") or 0)
        delta = new_elapsed - old_elapsed
        if abs(delta) >= _SLOWER_MIN_SECONDS and old_elapsed and abs(delta) / old_elapsed >= _SLOWER_MIN_RATIO:
            bucket = "slower" if delta > 0 else "faster"
            result[bucket].append(item(sid, test, before_s=round(old_elapsed, 2),
                                       after_s=round(new_elapsed, 2), delta_s=round(delta, 2)))
    for sid, test in base_tests.items():
        if sid not in target_tests:
            result["removed"].append(item(sid, test, status=test.get("status")))
    for key in result:
        result[key].sort(key=lambda row: (str(row["suite_name"]).lower(), str(row["test_name"]).lower()))
    result["slower"].sort(key=lambda row: -row["delta_s"])
    result["faster"].sort(key=lambda row: row["delta_s"])

    def describe(entry: HistoryEntry) -> dict[str, Any]:
        return {"execution_id": entry.execution_id, "timestamp": entry.timestamp,
                "system_version": entry.system_version, "total": entry.total,
                "passed": entry.passed, "failed": entry.failed, "skipped": entry.skipped,
                "pass_rate": entry.pass_rate, "elapsed_s": entry.elapsed_s,
                "metadata": dict(entry.metadata)}

    return {
        "base": describe(base),
        "target": describe(target),
        "delta": {
            "total": target.total - base.total,
            "failed": target.failed - base.failed,
            "pass_rate": round(target.pass_rate - base.pass_rate, 1),
            "elapsed_s": round(target.elapsed_s - base.elapsed_s, 1),
        },
        "counts": {key: len(value) for key, value in result.items()},
        **result,
    }


def health(
    latest_rate: float,
    previous_rate: float | None,
    days_since_last: float | None,
    flaky_count: int,
    regressions: int,
    thresholds: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Traffic-light status with the reasons that produced it."""
    limits = thresholds or health_thresholds()
    reasons: list[str] = []
    status = "healthy"
    if latest_rate < limits["critical_rate"]:
        status = "critical"
        reasons.append(f"Aprovação {latest_rate:.1f}% abaixo de {limits['critical_rate']:.0f}%")
    if days_since_last is not None and days_since_last > limits["stale_days"]:
        if status == "healthy":
            status = "stale"
        reasons.append(f"Última execução há {int(days_since_last)} dias")
    if latest_rate < limits["warning_rate"] and status == "healthy":
        status = "warning"
    if latest_rate < limits["warning_rate"] and latest_rate >= limits["critical_rate"]:
        reasons.append(f"Aprovação {latest_rate:.1f}% abaixo de {limits['warning_rate']:.0f}%")
    if previous_rate is not None and previous_rate - latest_rate >= PASS_RATE_DROP_WARNING:
        if status == "healthy":
            status = "warning"
        reasons.append(f"Queda de {previous_rate - latest_rate:.1f} p.p. desde a execução anterior")
    if regressions:
        if status == "healthy":
            status = "warning"
        reasons.append(f"{regressions} regressão(ões) nova(s)")
    if flaky_count:
        if status == "healthy":
            status = "warning"
        reasons.append(f"{flaky_count} teste(s) instável(is)")
    return {"status": status, "label": HEALTH_LABELS[status], "reasons": reasons}


def application_indicators(
    metadata: dict[str, Any],
    history: list[HistoryEntry],
    now: datetime | None = None,
) -> dict[str, Any]:
    """Compact per-system indicators used by the catalog overview cards."""
    latest = history[-1]
    previous = history[-2] if len(history) > 1 else None
    quarantine = set((metadata.get("quarantine") or {}).keys())
    reference = now or datetime.now(timezone.utc)
    last_run = parse_timestamp(latest.timestamp)
    days_since_last = (
        round(max(0.0, (reference - last_run).total_seconds() / 86400), 1) if last_run else None
    )
    effective = effective_counts(latest, quarantine)
    previous_rate = effective_counts(previous, quarantine)["pass_rate"] if previous else None
    flaky = HistoryManager.detect_flaky_tests(history)
    flaky = [item for item in flaky if item["stable_id"] not in quarantine]
    classifications = HistoryManager.classify_failures(history)
    regressions = sum(
        1 for sid, item in classifications.items()
        if item["kind"] == "regression" and sid not in quarantine
    )
    target = metadata.get("automation_target")
    coverage = round(100 * latest.total / target, 1) if target else None
    inventory = inventory_delta(previous, latest)
    tags = tag_stats(latest)
    return {
        "days_since_last": days_since_last,
        "effective": effective,
        "flaky_count": len(flaky),
        "regressions": regressions,
        "quarantined_count": len(quarantine),
        "automation_target": target,
        "coverage_pct": coverage,
        "tests_added": inventory["added_count"],
        "tests_removed": inventory["removed_count"],
        "tests_delta": inventory["total_delta"],
        "critical": critical_summary(tags),
        "metadata": dict(latest.metadata),
        "health": health(effective["pass_rate"], previous_rate, days_since_last,
                         len(flaky), regressions),
    }


def system_insights(
    metadata: dict[str, Any],
    history: list[HistoryEntry],
    triage: dict[str, dict[str, Any]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Full quality picture of one system for the report and the public API."""
    if not history:
        return {}
    latest = history[-1]
    indicators = application_indicators(metadata, history, now=now)
    triage = triage or {}
    failing = [test for test in latest.tests if test.get("status") == "FAIL"]
    by_category: dict[str, int] = {}
    for test in failing:
        entry = triage.get(str(test.get("stable_id")))
        key = entry["category_label"] if entry else "Sem triagem"
        by_category[key] = by_category.get(key, 0) + 1
    quarantine = metadata.get("quarantine") or {}
    return {
        **indicators,
        "mttr": mean_time_to_repair(history, now=now),
        "signatures": failure_signatures(latest),
        "tags": tags_for_display(latest),
        "triage_summary": {
            "failing": len(failing),
            "untriaged": sum(1 for test in failing if str(test.get("stable_id")) not in triage),
            "by_category": by_category,
        },
        "quarantine": sorted(quarantine.values(), key=lambda item: str(item.get("created_at"))),
        "inventory": inventory_delta(history[-2] if len(history) > 1 else None, latest),
        "duration_trend": [
            {"timestamp": entry.timestamp, "elapsed_s": entry.elapsed_s,
             "system_version": entry.system_version}
            for entry in history[-30:]
        ],
    }


def tags_for_display(entry: HistoryEntry, limit: int = 30) -> list[dict[str, Any]]:
    return tag_stats(entry)[:limit]
