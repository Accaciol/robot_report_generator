"""Notificações opcionais pós-importação via Webhook (JSON, Slack e Microsoft Teams)."""
from __future__ import annotations

import json
import os
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

from models import ExecutionStats

VALID_FORMATS = ("json", "slack", "teams")
VALID_TRIGGERS = ("always", "failures", "regressions")
DEFAULT_TIMEOUT_SECONDS = 10.0
MAX_TIMEOUT_SECONDS = 60.0
MAX_FAILURE_HIGHLIGHTS = 10


def _validate_webhook_url(url: str) -> str:
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("ROBOT_REPORT_WEBHOOK_URL deve ser uma URL HTTP ou HTTPS válida.")
    return cleaned


def _configured_timeout(raw: str | None) -> float:
    if not raw:
        return DEFAULT_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError("ROBOT_REPORT_WEBHOOK_TIMEOUT deve ser um número positivo.") from exc
    if value <= 0 or value > MAX_TIMEOUT_SECONDS:
        raise ValueError(
            f"ROBOT_REPORT_WEBHOOK_TIMEOUT deve estar entre 0 e {int(MAX_TIMEOUT_SECONDS)} segundos."
        )
    return value


def _failure_summary(
    failure_classifications: dict[str, dict[str, object]] | None,
) -> dict[str, Any]:
    classifications = failure_classifications or {}
    counts = {"regression": 0, "recurrent": 0, "new_failure": 0}
    highlights: list[dict[str, Any]] = []
    for stable_id, info in classifications.items():
        kind = str(info.get("kind", "new_failure"))
        if kind in counts:
            counts[kind] += 1
        highlights.append(
            {
                "stable_id": stable_id,
                "test_name": str(info.get("test_name", stable_id)),
                "suite_name": str(info.get("suite_name", "")),
                "kind": kind,
                "label": str(info.get("label", kind)),
                "consecutive_failures": int(info.get("consecutive_failures", 1)),
            }
        )
    priority = {"regression": 0, "new_failure": 1, "recurrent": 2}
    highlights.sort(key=lambda item: (priority.get(item["kind"], 3), -item["consecutive_failures"]))
    return {
        "counts": counts,
        "highlights": highlights[:MAX_FAILURE_HIGHLIGHTS],
    }


def should_notify(
    trigger: str,
    stats: ExecutionStats,
    delta_stats: dict[str, object] | None = None,
    failure_classifications: dict[str, dict[str, object]] | None = None,
) -> bool:
    """Decide se a importação atende ao critério configurado de notificação."""
    normalized = (trigger or "failures").strip().lower()
    if normalized not in VALID_TRIGGERS:
        raise ValueError(
            f"ROBOT_REPORT_WEBHOOK_ON inválido: {trigger!r}. Use {', '.join(VALID_TRIGGERS)}."
        )
    if normalized == "always":
        return True

    delta = delta_stats or {}
    pass_rate_drop = float(delta.get("pass_rate_delta", 0) or 0) < 0
    has_regression = any(
        str(info.get("kind", "")) == "regression"
        for info in (failure_classifications or {}).values()
    )
    if normalized == "regressions":
        return has_regression or pass_rate_drop
    return stats.failed > 0 or has_regression or pass_rate_drop


def build_report_url(public_base_url: str | None, system_id: str) -> str:
    if not public_base_url or not public_base_url.strip():
        return ""
    base = public_base_url.strip().rstrip("/")
    if base.endswith("/public"):
        return f"{base}?system={quote(system_id, safe='')}"
    return f"{base}/public?system={quote(system_id, safe='')}"


def build_webhook_payload(
    format_name: str,
    *,
    system_id: str,
    system_name: str,
    system_version: str,
    execution_id: str,
    execution_date: str,
    stats: ExecutionStats,
    delta_stats: dict[str, object] | None = None,
    flaky_tests: list[dict[str, object]] | None = None,
    failure_classifications: dict[str, dict[str, object]] | None = None,
    report_url: str = "",
) -> dict[str, Any]:
    """Monta o payload no formato json, slack ou teams."""
    fmt = (format_name or "json").strip().lower()
    if fmt not in VALID_FORMATS:
        raise ValueError(
            f"ROBOT_REPORT_WEBHOOK_FORMAT inválido: {format_name!r}. Use {', '.join(VALID_FORMATS)}."
        )

    delta = delta_stats or {}
    flaky = flaky_tests or []
    failures = _failure_summary(failure_classifications)
    counts = failures["counts"]
    status_label = "FALHA" if stats.failed > 0 else "SUCESSO"
    delta_str = str(delta.get("pass_rate_delta_str", "")) if delta.get("has_delta") else ""
    pass_rate_display = f"{stats.pass_rate}%" + (f" ({delta_str})" if delta_str else "")

    if fmt == "json":
        return {
            "event": "execution_imported",
            "status": status_label,
            "system": {
                "id": system_id,
                "name": system_name,
                "version": system_version,
            },
            "execution": {
                "id": execution_id,
                "timestamp": execution_date,
            },
            "stats": {
                "total": stats.total,
                "passed": stats.passed,
                "failed": stats.failed,
                "skipped": stats.skipped,
                "pass_rate": stats.pass_rate,
                "elapsed_s": round(stats.elapsed_s, 2),
            },
            "delta": delta,
            "failures": failures,
            "flaky_count": len(flaky),
            "report_url": report_url or None,
        }

    headline = f"[{status_label}] {system_name} ({system_version}) — {pass_rate_display} de aprovação"
    summary_line = (
        f"Total: {stats.total} | Passou: {stats.passed} | Falhou: {stats.failed} | "
        f"Ignorado: {stats.skipped} | Instáveis: {len(flaky)}"
    )
    failure_lines = [
        f"• {item['test_name']} ({item['label']})" for item in failures["highlights"][:5]
    ]

    if fmt == "slack":
        blocks: list[dict[str, Any]] = [
            {
                "type": "header",
                "text": {"type": "plain_text", "text": headline[:150]},
            },
            {
                "type": "section",
                "fields": [
                    {"type": "mrkdwn", "text": f"*Sistema:*\n{system_name} (`{system_id}`)"},
                    {"type": "mrkdwn", "text": f"*Versão:*\n{system_version}"},
                    {"type": "mrkdwn", "text": f"*Aprovação:*\n{pass_rate_display}"},
                    {"type": "mrkdwn", "text": f"*Falhas:*\n{stats.failed} (Regressões: {counts['regression']}, Recorrentes: {counts['recurrent']})"},
                ],
            },
            {
                "type": "context",
                "elements": [{"type": "mrkdwn", "text": f"{summary_line} · Execução `{execution_id[:8]}`"}],
            },
        ]
        if failure_lines:
            blocks.append(
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": "*Principais falhas:*\n" + "\n".join(failure_lines)},
                }
            )
        if report_url:
            blocks.append(
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": f"<{report_url}|Abrir relatório no catálogo>"},
                }
            )
        return {"text": f"{headline}\n{summary_line}", "blocks": blocks}

    # Microsoft Teams MessageCard
    theme_color = "D93025" if stats.failed > 0 else "1E8E3E"
    facts = [
        {"name": "Sistema", "value": f"{system_name} ({system_id})"},
        {"name": "Versão", "value": system_version},
        {"name": "Aprovação", "value": pass_rate_display},
        {"name": "Resultados", "value": summary_line},
        {
            "name": "Classificação de falhas",
            "value": (
                f"Regressões novas: {counts['regression']} · "
                f"Recorrentes: {counts['recurrent']} · "
                f"Novas falhas: {counts['new_failure']}"
            ),
        },
        {"name": "Execução", "value": f"{execution_date} ({execution_id[:8]})"},
    ]
    section: dict[str, Any] = {
        "activityTitle": headline,
        "facts": facts,
        "markdown": True,
    }
    if failure_lines:
        section["text"] = "**Principais falhas:**\n\n" + "\n\n".join(failure_lines)

    card: dict[str, Any] = {
        "@type": "MessageCard",
        "@context": "http://schema.org/extensions",
        "themeColor": theme_color,
        "summary": headline,
        "sections": [section],
    }
    if report_url:
        card["potentialAction"] = [
            {
                "@type": "OpenUri",
                "name": "Abrir relatório",
                "targets": [{"os": "default", "uri": report_url}],
            }
        ]
    return card


def send_webhook(
    url: str,
    payload: dict[str, Any],
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    token: str | None = None,
) -> int:
    """Envia o payload JSON via HTTP POST e retorna o status HTTP."""
    validated_url = _validate_webhook_url(url)
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": "robot-report-generator",
    }
    if token and token.strip():
        headers["Authorization"] = f"Bearer {token.strip()}"

    req = Request(validated_url, data=body, headers=headers, method="POST")
    try:
        with urlopen(req, timeout=timeout) as response:
            status = getattr(response, "status", None) or response.getcode()
            if status >= 400:
                raise RuntimeError(f"Webhook retornou HTTP {status}.")
            return int(status)
    except HTTPError as exc:
        raise RuntimeError(f"Webhook retornou HTTP {exc.code}.") from exc
    except URLError as exc:
        raise RuntimeError(f"Falha de rede ao chamar webhook: {exc.reason}") from exc


def notify_if_configured(
    *,
    system_id: str,
    system_name: str,
    system_version: str,
    execution_id: str,
    execution_date: str,
    stats: ExecutionStats,
    delta_stats: dict[str, object] | None = None,
    flaky_tests: list[dict[str, object]] | None = None,
    failure_classifications: dict[str, dict[str, object]] | None = None,
) -> bool:
    """Envia notificação somente quando ROBOT_REPORT_WEBHOOK_URL está configurado e o gatilho é atendido."""
    url = os.environ.get("ROBOT_REPORT_WEBHOOK_URL", "").strip()
    if not url:
        return False

    trigger = os.environ.get("ROBOT_REPORT_WEBHOOK_ON", "failures")
    if not should_notify(trigger, stats, delta_stats, failure_classifications):
        return False

    fmt = os.environ.get("ROBOT_REPORT_WEBHOOK_FORMAT", "json")
    timeout = _configured_timeout(os.environ.get("ROBOT_REPORT_WEBHOOK_TIMEOUT"))
    token = os.environ.get("ROBOT_REPORT_WEBHOOK_TOKEN")
    report_url = build_report_url(os.environ.get("ROBOT_REPORT_PUBLIC_URL"), system_id)
    payload = build_webhook_payload(
        fmt,
        system_id=system_id,
        system_name=system_name,
        system_version=system_version,
        execution_id=execution_id,
        execution_date=execution_date,
        stats=stats,
        delta_stats=delta_stats,
        flaky_tests=flaky_tests,
        failure_classifications=failure_classifications,
        report_url=report_url,
    )
    send_webhook(url, payload, timeout=timeout, token=token)
    return True
