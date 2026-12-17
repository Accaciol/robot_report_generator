"""Helpers for execution history analysis and test snapshots."""
from __future__ import annotations

from datetime import datetime
import os

from models import ExecutionStats, HistoryEntry, SuiteResult

MAX_SNAPSHOT_MESSAGE = 2000
DEFAULT_FLAKY_WINDOW = 20


def flaky_window() -> int | None:
    """Number of recent executions analysed for flakiness (0 = whole history)."""
    raw = os.environ.get("ROBOT_REPORT_FLAKY_WINDOW", str(DEFAULT_FLAKY_WINDOW))
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_FLAKY_WINDOW
    return value if value > 0 else None


class HistoryManager:
    """Analysis helpers retained for callers; SQLiteStore owns persistence."""

    @staticmethod
    def _timestamp(value: str | datetime | None) -> str:
        if not value:
            return datetime.now().isoformat(timespec="seconds")
        if isinstance(value, datetime):
            return value.isoformat(timespec="seconds")
        value_str = str(value)
        for fmt in ("%Y%m%d %H:%M:%S.%f", "%Y%m%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.strptime(value_str, fmt).isoformat(timespec="seconds")
            except ValueError:
                continue
        return value_str

    @staticmethod
    def _test_snapshots(suites: list[SuiteResult]) -> list[dict[str, object]]:
        snapshots: list[dict[str, object]] = []

        def collect(suite: SuiteResult) -> None:
            for test in suite.tests:
                snapshots.append(
                    {
                        "stable_id": test.stable_id,
                        "suite_name": test.suite_name or suite.name,
                        "test_name": test.name,
                        "status": test.status.value,
                        "elapsed_s": round(test.elapsed_s, 2),
                        "artifacts": sum(
                            len(keyword.artifacts) for keyword in test.keywords
                        ),
                        # Mensagem só é útil (e só ocupa espaço) quando o teste falha.
                        "message": (test.message or "")[:MAX_SNAPSHOT_MESSAGE]
                        if test.is_failed else "",
                        "tags": sorted({str(tag) for tag in test.tags}),
                    }
                )
            for child in suite.suites:
                collect(child)

        for suite in suites:
            collect(suite)
        return snapshots

    @staticmethod
    def detect_flaky_tests(
        history: list[HistoryEntry], window: int | None | bool = True
    ) -> list[dict[str, object]]:
        """Identifica testes que alternaram entre PASS e FAIL nas execuções recentes.

        ``window`` limita a análise às últimas N execuções; ``True`` usa
        ROBOT_REPORT_FLAKY_WINDOW (padrão 20) e ``None`` analisa todo o histórico.
        """
        if window is True:
            window = flaky_window()
        if window:
            history = history[-int(window):]
        if len(history) < 2:
            return []

        test_runs: dict[str, list[tuple[str, str, str]]] = {}
        for entry in history:
            for t in entry.tests:
                sid = str(t.get("stable_id", ""))
                st = str(t.get("status", ""))
                tname = str(t.get("test_name", sid))
                sname = str(t.get("suite_name", ""))
                if sid not in test_runs:
                    test_runs[sid] = []
                test_runs[sid].append((st, tname, sname))

        flaky = []
        for sid, runs in test_runs.items():
            if len(runs) < 2:
                continue
            flips = 0
            pass_count = 0
            fail_count = 0
            prev_status = None
            for st, _, _ in runs:
                if st == "PASS":
                    pass_count += 1
                elif st == "FAIL":
                    fail_count += 1
                if prev_status is not None and st in ("PASS", "FAIL") and prev_status in ("PASS", "FAIL") and st != prev_status:
                    flips += 1
                if st in ("PASS", "FAIL"):
                    prev_status = st

            if flips >= 1 and pass_count >= 1 and fail_count >= 1:
                total = len(runs)
                effective_runs = pass_count + fail_count
                max_transitions = max(1, effective_runs - 1)
                stability = round(max(0.0, (1.0 - (flips / max_transitions)) * 100), 1)
                _, tname, sname = runs[-1]
                flaky.append({
                    "stable_id": sid,
                    "test_name": tname,
                    "suite_name": sname,
                    "flips": flips,
                    "total_runs": total,
                    "pass_count": pass_count,
                    "fail_count": fail_count,
                    "stability": stability,
                    "last_status": runs[-1][0],
                })

        flaky.sort(key=lambda x: (x["flips"], -float(x["stability"])), reverse=True)
        return flaky

    @staticmethod
    def classify_failures(history: list[HistoryEntry]) -> dict[str, dict[str, object]]:
        """Classifica falhas da execução mais recente como regressão nova, recorrente ou nova falha."""
        if not history:
            return {}

        latest = history[-1]
        previous_entries = history[:-1]
        classifications: dict[str, dict[str, object]] = {}

        for test in latest.tests:
            if str(test.get("status", "")) != "FAIL":
                continue
            sid = str(test.get("stable_id", ""))
            if not sid:
                continue

            previous_status: str | None = None
            consecutive_failures = 1
            streak_active = True
            total_failures = 1

            for entry in reversed(previous_entries):
                matched = next(
                    (item for item in entry.tests if str(item.get("stable_id", "")) == sid),
                    None,
                )
                if matched is None:
                    streak_active = False
                    continue
                status = str(matched.get("status", ""))
                if previous_status is None:
                    previous_status = status
                if status == "FAIL":
                    total_failures += 1
                    if streak_active:
                        consecutive_failures += 1
                else:
                    streak_active = False

            if consecutive_failures >= 2:
                kind = "recurrent"
                label = f"Falha recorrente ({consecutive_failures}x seguidas)"
            elif previous_status == "PASS":
                kind = "regression"
                label = "Regressão nova"
            else:
                kind = "new_failure"
                label = "Nova falha"

            classifications[sid] = {
                "kind": kind,
                "label": label,
                "consecutive_failures": consecutive_failures,
                "total_failures": total_failures,
                "previous_status": previous_status,
                "test_name": str(test.get("test_name", sid)),
                "suite_name": str(test.get("suite_name", "")),
            }

        return classifications

    @staticmethod
    def build_test_histories(
        history: list[HistoryEntry],
        query: str = "",
        start_date: str | None = None,
        end_date: str | None = None,
        system_version: str | None = None,
    ) -> list[dict[str, object]]:
        """Agrupa a linha do tempo detalhada por teste com filtros opcionais de data, versão e busca."""
        filtered_entries: list[HistoryEntry] = []
        version_term = (system_version or "").strip().lower()
        query_term = (query or "").strip().lower()

        for entry in history:
            day = str(entry.timestamp or "")[:10]
            if start_date and day < start_date:
                continue
            if end_date and day > end_date:
                continue
            if version_term and version_term not in str(entry.system_version or "").lower():
                continue
            filtered_entries.append(entry)

        classifications = HistoryManager.classify_failures(filtered_entries)
        grouped: dict[str, dict[str, object]] = {}

        for entry in filtered_entries:
            for test in entry.tests:
                sid = str(test.get("stable_id", ""))
                if not sid:
                    continue
                test_name = str(test.get("test_name", sid))
                suite_name = str(test.get("suite_name", ""))
                if query_term and query_term not in f"{sid} {test_name} {suite_name}".lower():
                    continue
                bucket = grouped.setdefault(
                    sid,
                    {
                        "stable_id": sid,
                        "test_name": test_name,
                        "suite_name": suite_name,
                        "runs": [],
                    },
                )
                bucket["test_name"] = test_name
                bucket["suite_name"] = suite_name
                bucket["runs"].append(
                    {
                        "execution_id": entry.execution_id,
                        "timestamp": entry.timestamp,
                        "version": entry.version,
                        "system_version": entry.system_version,
                        "status": str(test.get("status", "")),
                        "elapsed_s": round(float(test.get("elapsed_s", 0.0)), 2),
                    }
                )

        results: list[dict[str, object]] = []
        for sid, bucket in grouped.items():
            runs: list[dict[str, object]] = bucket["runs"]  # type: ignore[assignment]
            pass_count = sum(1 for r in runs if r["status"] == "PASS")
            fail_count = sum(1 for r in runs if r["status"] == "FAIL")
            skip_count = sum(1 for r in runs if r["status"] == "SKIP")
            flips = 0
            prev_status: str | None = None
            for r in runs:
                st = str(r["status"])
                if st in ("PASS", "FAIL"):
                    if prev_status is not None and st != prev_status:
                        flips += 1
                    prev_status = st
            effective_runs = pass_count + fail_count
            if effective_runs <= 1:
                stability = 100.0 if effective_runs == 1 else 0.0
            else:
                stability = round(max(0.0, (1.0 - (flips / (effective_runs - 1))) * 100), 1)
            avg_elapsed = round(
                sum(float(r["elapsed_s"]) for r in runs) / len(runs), 2
            ) if runs else 0.0
            results.append(
                {
                    "stable_id": sid,
                    "test_name": bucket["test_name"],
                    "suite_name": bucket["suite_name"],
                    "total_runs": len(runs),
                    "pass_count": pass_count,
                    "fail_count": fail_count,
                    "skip_count": skip_count,
                    "flips": flips,
                    "stability": stability,
                    "avg_elapsed_s": avg_elapsed,
                    "last_status": runs[-1]["status"] if runs else "",
                    "failure_classification": classifications.get(sid),
                    "runs": runs,
                }
            )

        results.sort(
            key=lambda item: (
                item["last_status"] != "FAIL",
                -int(item["flips"]),
                float(item["stability"]),
                str(item["suite_name"]).lower(),
                str(item["test_name"]).lower(),
            )
        )
        return results

    @staticmethod
    def compute_delta_stats(current_stats: ExecutionStats, history: list[HistoryEntry]) -> dict[str, object]:
        """Calcula a variação de métricas em relação à execução anterior."""
        if len(history) < 2:
            return {}
        prev = history[-2]
        pass_rate_delta = round(current_stats.pass_rate - prev.pass_rate, 2)
        elapsed_delta = round(current_stats.elapsed_s - prev.elapsed_s, 2)
        failed_delta = current_stats.failed - prev.failed

        return {
            "has_delta": True,
            "prev_version": prev.version,
            "pass_rate_delta": pass_rate_delta,
            "pass_rate_delta_str": f"+{pass_rate_delta}%" if pass_rate_delta > 0 else f"{pass_rate_delta}%",
            "elapsed_delta": elapsed_delta,
            "elapsed_delta_str": f"+{elapsed_delta:.1f}s" if elapsed_delta > 0 else f"{elapsed_delta:.1f}s",
            "failed_delta": failed_delta,
            "failed_delta_str": f"+{failed_delta}" if failed_delta > 0 else f"{failed_delta}",
        }
