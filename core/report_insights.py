"""Derived content for the HTML execution report.

Pure functions over ``ReportData``: the CLI, the web server and the catalog
render the same summary, diffs, timeline and exports from the same rules.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import re
from statistics import median
from typing import Any, Iterable

from core.quality_insights import (HEALTH_LABELS, critical_tags, failure_signature,
                                   health_thresholds)
from models import HistoryEntry, KeywordResult, ReportData, Status, SuiteResult, TestResult

MAX_TIMELINE_TESTS = 2000
MAX_LOG_HIGHLIGHTS = 100
MAX_EXPORT_MESSAGE = 1000
ANOMALY_MIN_RUNS = 3
ANOMALY_RATIO = 1.5
ANOMALY_MIN_SECONDS = 2.0
FEATURE_WARNING_RATE = 95.0
FEATURE_CRITICAL_RATE = 80.0
HIGHLIGHT_LEVELS = ("WARN", "ERROR")

_NOT_EQUAL_RE = re.compile(r"^(?:(?P<prefix>.*?):\s)?(?P<left>.+?) != (?P<right>.+)$", re.DOTALL)
_CONTAIN_RE = re.compile(r"^'(?P<left>.*)' does not contain '(?P<right>.*)'$", re.DOTALL)


# ---- Iteração -------------------------------------------------------------
def iter_tests(suites: Iterable[SuiteResult]):
    for suite in suites:
        yield from suite.tests
        yield from iter_tests(suite.suites)


def iter_suites(suites: Iterable[SuiteResult]):
    for suite in suites:
        yield suite
        yield from iter_suites(suite.suites)


def _iter_keyword_tree(keywords: Iterable[KeywordResult], path: tuple[str, ...] = ()):
    for keyword in keywords:
        current = path + (keyword.gherkin_step or keyword.name,)
        yield keyword, current
        yield from _iter_keyword_tree(keyword.children, current)


# ---- Diferença entre esperado e obtido -------------------------------------
def _split_difference(left: str, right: str) -> tuple[list[str], list[str]]:
    """Split two strings into (common prefix, differing middle, common suffix)."""
    prefix = 0
    limit = min(len(left), len(right))
    while prefix < limit and left[prefix] == right[prefix]:
        prefix += 1
    suffix = 0
    while (suffix < limit - prefix
           and left[len(left) - 1 - suffix] == right[len(right) - 1 - suffix]):
        suffix += 1
    def parts(value: str) -> list[str]:
        end = len(value) - suffix
        return [value[:prefix], value[prefix:end], value[end:]]
    return parts(left), parts(right)


def failure_diff(message: str) -> dict[str, Any] | None:
    """Recognise Robot comparison failures and describe what differs.

    ``Should Be Equal`` reports ``first != second`` (first = obtained value) and
    a unified diff for multi-line strings; ``Should Contain`` reports
    ``'x' does not contain 'y'``.
    """
    text = (message or "").strip()
    if not text:
        return None
    if "\n--- first\n+++ second" in text or text.startswith("Multiline strings are different"):
        lines = []
        for line in text.splitlines()[1:]:
            if line.startswith(("---", "+++")):
                continue
            kind = "removed" if line.startswith("-") else "added" if line.startswith("+") else (
                "hunk" if line.startswith("@@") else "same")
            lines.append({"kind": kind, "text": line})
        return {"type": "unified", "lines": lines[:200]} if lines else None
    if "\n" in text:
        return None
    match = _CONTAIN_RE.match(text)
    if match:
        return {
            "type": "contain",
            "left_label": "Valor obtido",
            "right_label": "Deveria conter",
            "left": [match["left"], "", ""],
            "right": ["", match["right"], ""],
        }
    match = _NOT_EQUAL_RE.match(text)
    if match:
        left, right = match["left"], match["right"]
        left_parts, right_parts = _split_difference(left, right)
        return {
            "type": "equal",
            "context": match["prefix"] or "",
            "left_label": "Obtido",
            "right_label": "Esperado",
            "left": left_parts,
            "right": right_parts,
        }
    return None


# ---- Duração comparada com o histórico --------------------------------------
def duration_anomalies(
    history: list[HistoryEntry],
    tests: list[TestResult],
    detailed_execution_id: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Tests much slower than their own historical median (excluding this run)."""
    previous = history
    if detailed_execution_id:
        index = next((i for i, entry in enumerate(history)
                      if entry.execution_id == detailed_execution_id), None)
        previous = history[:index] if index is not None else history
    samples: dict[str, list[float]] = {}
    for entry in previous:
        for test in entry.tests:
            if test.get("status") in ("PASS", "FAIL"):
                samples.setdefault(str(test.get("stable_id")), []).append(float(test.get("elapsed_s") or 0))
    result: dict[str, dict[str, Any]] = {}
    for test in tests:
        runs = samples.get(test.stable_id, [])
        if len(runs) < ANOMALY_MIN_RUNS:
            continue
        typical = median(runs)
        if typical <= 0:
            continue
        ratio = test.elapsed_s / typical
        result[test.stable_id] = {
            "median_s": round(typical, 2),
            "ratio": round(ratio, 2),
            "delta_pct": round((ratio - 1) * 100),
            "runs": len(runs),
            "slow": ratio >= ANOMALY_RATIO and test.elapsed_s - typical >= ANOMALY_MIN_SECONDS,
        }
    return result


# ---- Linha do tempo --------------------------------------------------------
def _parse_iso(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def timeline(suites: list[SuiteResult]) -> dict[str, Any]:
    """Start offset and duration of each test, for the Gantt chart."""
    rows = []
    for test in iter_tests(suites):
        start = _parse_iso(test.start_time)
        if start is None:
            continue
        rows.append((start, test))
    if not rows:
        return {"rows": [], "truncated": 0, "total_s": 0}
    rows.sort(key=lambda item: item[0])
    origin = rows[0][0]
    data = []
    for start, test in rows[:MAX_TIMELINE_TESTS]:
        offset = (start - origin).total_seconds()
        data.append({
            "sid": test.stable_id,
            "name": test.name,
            "suite": test.suite_name,
            "start": round(offset, 3),
            "elapsed": round(test.elapsed_s, 3),
            "status": test.status.value,
        })
    total = max((row["start"] + row["elapsed"] for row in data), default=0)
    return {"rows": data, "truncated": max(0, len(rows) - MAX_TIMELINE_TESTS), "total_s": round(total, 3)}


# ---- Reexecução ------------------------------------------------------------
def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def rerun_commands(suites: list[SuiteResult]) -> dict[str, Any] | None:
    failed = [test for test in iter_tests(suites) if test.status == Status.FAIL]
    if not failed:
        return None
    source = next((suite.source for suite in suites if suite.source), "")
    target = Path(source).name if source else "<pasta-dos-testes>"
    by_name = " ".join(f"--test {_quote(test.full_name or test.name)}" for test in failed[:50])
    return {
        "count": len(failed),
        "rerunfailed": f"robot --rerunfailed output.xml --output rerun.xml {target}",
        "by_test": f"robot {by_name} {target}",
        "merge": "rebot --merge output.xml rerun.xml",
        "truncated": len(failed) > 50,
    }


# ---- Visão por funcionalidade ------------------------------------------------
def feature_health(passed: int, total: int, failed: int) -> str:
    if not total:
        return "empty"
    rate = 100 * passed / total
    if failed and rate < FEATURE_CRITICAL_RATE:
        return "critical"
    if failed or rate < FEATURE_WARNING_RATE:
        return "warning"
    return "healthy"


def feature_groups(suites: list[SuiteResult]) -> list[dict[str, Any]]:
    """One row per suite that holds tests (a BDD feature), worst first."""
    groups = []
    for suite in iter_suites(suites):
        if not suite.tests:
            continue
        tests = suite.tests
        counts = {status: sum(1 for t in tests if t.status.value == status)
                  for status in ("PASS", "FAIL", "SKIP")}
        total = len(tests)
        groups.append({
            "name": suite.name,
            "total": total,
            "passed": counts["PASS"],
            "failed": counts["FAIL"],
            "skipped": counts["SKIP"],
            "pass_rate": round(100 * counts["PASS"] / total, 1) if total else 0.0,
            "health": feature_health(counts["PASS"], total, counts["FAIL"]),
            "failing": [t.name for t in tests if t.status == Status.FAIL][:5],
            "setup_failed": bool(suite.message) and suite.status == "FAIL",
        })
    order = {"critical": 0, "warning": 1, "healthy": 2, "empty": 3}
    return sorted(groups, key=lambda item: (order[item["health"]], item["name"].lower()))


# ---- Destaques do log --------------------------------------------------------
def log_highlights(suites: list[SuiteResult]) -> list[dict[str, Any]]:
    """WARN and ERROR messages with where they happened."""
    found: list[dict[str, Any]] = []

    def collect(keywords: list[KeywordResult], owner: str, sid: str, suite: str) -> None:
        for keyword, path in _iter_keyword_tree(keywords):
            for message in keyword.log:
                if message.level in HIGHLIGHT_LEVELS and len(found) < MAX_LOG_HIGHLIGHTS:
                    found.append({"level": message.level, "text": message.text, "test": owner,
                                  "sid": sid, "suite": suite, "path": " › ".join(path)})

    for suite in iter_suites(suites):
        collect(suite.setup, "Setup da suíte", "", suite.name)
        for test in suite.tests:
            collect(test.keywords, test.name, test.stable_id, suite.name)
        collect(suite.teardown, "Teardown da suíte", "", suite.name)
    return found


# ---- Exportação ---------------------------------------------------------------
def export_rows(data: ReportData) -> list[dict[str, Any]]:
    rows = []
    for test in iter_tests(data.suites):
        triage = data.triage.get(test.stable_id) or {}
        classification = data.failure_classifications.get(test.stable_id) or {}
        rows.append({
            "suite": test.suite_name,
            "test": test.name,
            "status": test.status.value,
            "elapsed_s": round(test.elapsed_s, 2),
            "tags": ", ".join(test.tags),
            "classification": classification.get("label", ""),
            "triage": triage.get("category_label", ""),
            "owner": triage.get("owner", ""),
            "ticket": triage.get("ticket", ""),
            "quarantined": "sim" if test.stable_id in data.quarantine else "",
            "message": (test.message or "")[:MAX_EXPORT_MESSAGE],
        })
    return rows


# ---- Resumo em linguagem natural ------------------------------------------------
def _plural(count: int, singular: str, plural: str) -> str:
    return f"{count} {singular if count == 1 else plural}"


def executive_summary(
    data: ReportData,
    features: list[dict[str, Any]],
    anomalies: dict[str, dict[str, Any]],
) -> list[str]:
    """Plain-language sentences describing the current execution."""
    stats = data.stats
    if not stats.total:
        return ["Nenhum cenário foi executado."]
    sentences = []
    first = (f"{_plural(stats.total, 'cenário executado', 'cenários executados')}"
             f"{' na versão ' + data.system_version if data.system_version else ''}: "
             f"{stats.pass_rate:.1f}% de aprovação")
    delta = data.delta_stats or {}
    if delta.get("has_delta") and delta.get("pass_rate_delta"):
        change = float(delta["pass_rate_delta"])
        first += f" ({'+' if change > 0 else ''}{change:.1f} p.p. em relação à execução anterior)"
    sentences.append(first + ".")

    if stats.failed == 0:
        sentences.append("Nenhuma falha nesta execução.")
    else:
        kinds: dict[str, list[str]] = {}
        for item in data.failure_classifications.values():
            kinds.setdefault(item["kind"], []).append(str(item.get("test_name", "")))
        parts = []
        if kinds.get("regression"):
            parts.append(_plural(len(kinds["regression"]), "regressão nova", "regressões novas")
                         + " (" + ", ".join(kinds["regression"][:3])
                         + ("…" if len(kinds["regression"]) > 3 else "") + ")")
        if kinds.get("recurrent"):
            parts.append(_plural(len(kinds["recurrent"]), "falha recorrente", "falhas recorrentes"))
        if kinds.get("new_failure"):
            parts.append(_plural(len(kinds["new_failure"]), "falha em teste novo ou sem histórico",
                                 "falhas em testes novos ou sem histórico"))
        sentences.append(f"{_plural(stats.failed, 'falha', 'falhas')}"
                         + (": " + "; ".join(parts) if parts else "") + ".")
        affected = [f["name"] for f in features if f["failed"]]
        if affected:
            sentences.append("Funcionalidades afetadas: " + ", ".join(affected[:5])
                             + (f" e mais {len(affected) - 5}" if len(affected) > 5 else "") + ".")

    failed_ids = [t.stable_id for t in iter_tests(data.suites) if t.status == Status.FAIL]
    if failed_ids and data.insights:
        causes: dict[str, int] = {}
        for sid in failed_ids:
            label = (data.triage.get(sid) or {}).get("category_label", "sem triagem")
            causes[label] = causes.get(label, 0) + 1
        sentences.append("Causas: " + ", ".join(f"{count} {label.lower()}" for label, count
                                                 in sorted(causes.items(), key=lambda kv: -kv[1])) + ".")

    critical = {tag.lower() for tag in critical_tags()}
    critical_tests = [t for t in iter_tests(data.suites)
                      if critical & {tag.lower() for tag in t.tags}]
    if critical_tests:
        broken = [t.name for t in critical_tests if t.status == Status.FAIL]
        if broken:
            sentences.append(f"Atenção: {_plural(len(broken), 'cenário crítico falhou', 'cenários críticos falharam')} "
                             f"({', '.join(broken[:3])}{'…' if len(broken) > 3 else ''}).")
        else:
            sentences.append(f"Todos os {len(critical_tests)} cenários críticos passaram.")

    if stats.skipped:
        sentences.append(f"{_plural(stats.skipped, 'cenário foi ignorado', 'cenários foram ignorados')} (SKIP).")
    if data.flaky_tests:
        sentences.append(f"{_plural(len(data.flaky_tests), 'teste instável', 'testes instáveis')} "
                         "nas execuções recentes.")
    if data.quarantine:
        sentences.append(f"{_plural(len(data.quarantine), 'teste está', 'testes estão')} em quarentena.")
    slow = [sid for sid, item in anomalies.items() if item["slow"]]
    if slow:
        sentences.append(f"{_plural(len(slow), 'teste ficou', 'testes ficaram')} bem mais lento(s) "
                         "que a mediana histórica.")
    return sentences


def headline(data: ReportData) -> dict[str, str]:
    """Overall status shown at the top of the report.

    Uses the catalog health when available; otherwise the pass rate against
    the same thresholds (any failure is at least "Atenção").
    """
    health = (data.insights or {}).get("health") if data.insights else None
    if health and health.get("status") in HEALTH_LABELS:
        return {"status": health["status"], "label": health["label"]}
    limits = health_thresholds()
    rate = data.stats.pass_rate
    if not data.stats.total:
        status = "stale"
    elif rate < limits["critical_rate"]:
        status = "critical"
    elif rate < limits["warning_rate"] or data.stats.failed:
        status = "warning"
    else:
        status = "healthy"
    return {"status": status, "label": HEALTH_LABELS[status]}


def build(data: ReportData) -> dict[str, Any]:
    """Everything the template needs beyond ReportData itself."""
    tests = list(iter_tests(data.suites))
    anomalies = duration_anomalies(data.history, tests, data.detailed_execution_id)
    features = feature_groups(data.suites)
    diffs = {test.stable_id: diff for test in tests
             if test.status == Status.FAIL and (diff := failure_diff(test.message))}
    signatures = {test.stable_id: failure_signature(test.message)
                  for test in tests if test.status == Status.FAIL}
    skipped = [test for test in tests if test.status == Status.SKIP]
    return {
        "headline": headline(data),
        "summary": executive_summary(data, features, anomalies),
        "features": features,
        "anomalies": anomalies,
        "slow_tests": sorted(
            ({"test": test, **anomalies[test.stable_id]} for test in tests
             if anomalies.get(test.stable_id, {}).get("slow")),
            key=lambda item: -item["ratio"],
        )[:20],
        "diffs": diffs,
        "signatures": signatures,
        "timeline": timeline(data.suites),
        "rerun": rerun_commands(data.suites),
        "log_highlights": log_highlights(data.suites),
        "export_rows": export_rows(data),
        "skipped_tests": skipped,
    }
