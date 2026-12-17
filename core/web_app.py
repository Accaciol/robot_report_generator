"""Routes and HTTP security rules for the local and shared report pages."""
from __future__ import annotations

import hmac
import json
import mimetypes
import os
import secrets
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from flask import Flask, Response, abort, jsonify, render_template, request, send_file

from core.catalog_overview import (GRANULARITIES, PERIODS, overview as build_overview,
                                   parse_iso_date)
from core.database_admin import (
    cleanup_orphaned_artifacts as remove_orphans,
    orphaned_artifacts,
)
from core.history_manager import HistoryManager
from core.import_service import DEFAULT_MAX_UPLOAD_BYTES, ImportService, _configured_limit
from core.report_renderer import ReportRenderer
from core.quality_insights import compare_executions, system_insights
from core.sqlite_store import FAILURE_CATEGORIES, SQLiteStore, default_database_path
from core.web_jobs import JobManager
from models import EXECUTION_METADATA_FIELDS
from core.web_services import (ReportCache, catalog_overview, catalog_systems, list_history,
                               remove_history)

_MAX_PUBLIC_PDF_SYSTEMS = 10
_MAX_PUBLIC_PDF_REQUEST_BYTES = 64 * 1024
_MAX_PUBLIC_PDF_TITLE_LENGTH = 200
_PUBLIC_PDF_MIN_INTERVAL_SECONDS = 10
_MIN_ADMIN_TOKEN_LENGTH = 24
# Sandbox do relatório: scripts, downloads (CSV e arquivos), pop-ups (links
# externos) e modais (diálogo de impressão). Sem allow-same-origin.
REPORT_SANDBOX = "allow-scripts allow-downloads allow-popups allow-modals"
# Arquivos originais oferecidos para download: nome público -> (pasta, arquivo).
_DOWNLOADABLE_FILES = {
    "output.xml": ("results", "output.xml", "output.xml do Robot"),
    "log.html": ("results", "log.html", "log.html do Robot"),
    "report.html": ("results", "report.html", "report.html do Robot"),
    "original.zip": ("", "original.zip", "ZIP enviado (resultados e evidências)"),
}


def _admin_token() -> str:
    """Fixed admin token from the environment, or a random one per start.

    A fixed token lets a shared server (Docker) keep the same admin link
    across restarts; it must be long enough not to be guessable.
    """
    configured = os.environ.get("ROBOT_REPORT_ADMIN_TOKEN", "").strip()
    if not configured:
        return secrets.token_urlsafe(32)
    if len(configured) < _MIN_ADMIN_TOKEN_LENGTH:
        raise RuntimeError(
            f"ROBOT_REPORT_ADMIN_TOKEN deve ter pelo menos {_MIN_ADMIN_TOKEN_LENGTH} caracteres."
        )
    return configured


def _execution_summary(entry) -> dict[str, Any]:  # noqa: ANN001 - HistoryEntry
    return {
        "execution_id": entry.execution_id,
        "timestamp": entry.timestamp,
        "system_version": entry.system_version,
        "total": entry.total,
        "passed": entry.passed,
        "failed": entry.failed,
        "skipped": entry.skipped,
        "pass_rate": entry.pass_rate,
        "elapsed_s": entry.elapsed_s,
        "metadata": dict(entry.metadata),
    }


def create_app(config: dict[str, Any] | None = None) -> Flask:
    """Build the Flask app and attach its import and background-job services."""
    frontend_root = Path(__file__).resolve().parent.parent / "frontend" / "web"
    app = Flask(
        __name__,
        template_folder=str(frontend_root / "templates"),
        static_folder=str(frontend_root / "static"),
    )
    if config:
        app.config.update(config)
    database = Path(app.config.get("DATABASE", default_database_path()))
    upload_limit = _configured_limit(
        "ROBOT_REPORT_MAX_UPLOAD_BYTES",
        DEFAULT_MAX_UPLOAD_BYTES,
    )
    app.config.update(
        SESSION_TOKEN=app.config.get("SESSION_TOKEN") or _admin_token(),
        INGEST_TOKEN=app.config.get("INGEST_TOKEN", os.environ.get("ROBOT_REPORT_INGEST_TOKEN", "")),
        LOCAL_ORIGIN="http://127.0.0.1:5000",
        DATABASE=database,
        MAX_CONTENT_LENGTH=upload_limit + 1024 * 1024,
    )
    jobs = JobManager()
    imports = ImportService(database)
    report_cache = ReportCache(ttl=float(app.config.get("REPORT_CACHE_SECONDS", 600)))
    app.extensions["report_cache"] = report_cache
    pdf_generation_lock = threading.Lock()
    pdf_rate_lock = threading.Lock()
    pdf_last_request: dict[str, float] = {}
    app.extensions["jobs"] = jobs
    app.extensions["imports"] = imports

    def valid_token(value: str | None) -> bool:
        return hmac.compare_digest((value or "").encode(), app.config["SESSION_TOKEN"].encode())

    def valid_ingest_token() -> bool:
        expected = str(app.config.get("INGEST_TOKEN", ""))
        supplied = request.headers.get("Authorization", "")
        if supplied.lower().startswith("bearer "):
            supplied = supplied[7:]
        return bool(expected) and hmac.compare_digest(supplied.encode(), expected.encode())

    @app.before_request
    def protect():
        if request.path.startswith("/api/automation/"):
            if not valid_ingest_token():
                abort(403)
            return
        public_path = (
            request.path == "/public"
            or request.path.startswith("/public/")
            or request.path in ("/static/public_catalog.js", "/static/public_catalog.css")
        )
        if public_path:
            # The shared catalog is intentionally read-only; all state changes stay local.
            if request.path == "/public/api/pdf":
                if request.method not in ("GET", "HEAD", "POST"):
                    abort(405)
                return
            if request.method not in ("GET", "HEAD"):
                abort(405)
            return
        origin = app.config["LOCAL_ORIGIN"]
        if request.host_url.rstrip("/") != origin:
            abort(403)
        if request.headers.get("Origin") not in (None, origin):
            abort(403)
        if request.headers.get("Sec-Fetch-Site") == "cross-site":
            abort(403)
        if request.path.startswith("/api/"):
            if not valid_token(request.headers.get("X-Session-Token")):
                abort(403)
            if request.method == "POST" and request.headers.get("Origin") != origin:
                abort(403)
        elif request.path.startswith("/reports/") and not valid_token(
            request.cookies.get("robot_session")
        ):
            abort(403)

    @app.after_request
    def headers(response):
        # Evidências e arquivos têm o id da execução na URL: o conteúdo nunca muda.
        immutable = request.path.startswith("/public/reports/") and (
            "/evidence/" in request.path or "/files/" in request.path)
        if not (immutable and response.status_code == 200):
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = (
            "SAMEORIGIN" if request.path.startswith("/public/reports/") else "DENY")
        is_embedded_report = request.path.startswith(("/reports/", "/public/reports/"))
        response.headers["Content-Security-Policy"] = (
            f"sandbox {REPORT_SANDBOX}"
            if is_embedded_report
            else (
                "default-src 'self'; script-src 'self'; style-src 'self'; "
                "object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
            )
        )
        return response

    @app.errorhandler(403)
    def forbidden(error):
        return jsonify(
            error="Acesso local não autorizado. Abra o endereço exibido no terminal."
        ), 403

    @app.errorhandler(400)
    def bad_request(error):
        return jsonify(error="Requisição inválida."), 400

    @app.errorhandler(413)
    def too_large(error):
        return jsonify(error="O ZIP excede o limite de upload configurado."), 413

    @app.route("/")
    def index():
        return render_template("index.html")

    @app.get("/public")
    def public_catalog():
        return render_template("public_catalog.html", title="Relatórios Robot Framework")

    @app.get("/public/api/systems")
    def public_systems():
        entries = SQLiteStore(Path(app.config["DATABASE"])).systems()
        systems = [
            {
                "id": metadata["id"],
                "name": metadata["name"],
                "executions": len(history),
                "system_version": history[-1].system_version if history else "",
            }
            for metadata, history, _ in entries
            if history
        ]
        return jsonify(systems=systems)

    @app.get("/public/api/overview")
    def public_overview():
        period = request.args.get("period", "30")
        start_date = request.args.get("start_date", "").strip() or None
        end_date = request.args.get("end_date", "").strip() or None
        version = request.args.get("version", "").strip() or None
        granularity = request.args.get("granularity", "day")
        if period != "custom" and period not in PERIODS:
            return jsonify(error="Período inválido."), 400
        if granularity not in GRANULARITIES:
            return jsonify(error="Agrupamento inválido."), 400
        entries = SQLiteStore(Path(app.config["DATABASE"])).systems()
        try:
            payload = build_overview(
                entries,
                period,
                start_date=start_date,
                end_date=end_date,
                system_version=version,
                granularity=granularity,
            )
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        return jsonify(payload)

    @app.get("/public/api/systems/<system_id>/tests/history")
    def public_system_test_history(system_id: str):
        query = request.args.get("test", "").strip()
        start_date = request.args.get("start_date", "").strip() or None
        end_date = request.args.get("end_date", "").strip() or None
        version = request.args.get("version", "").strip() or None
        try:
            SQLiteStore.validate_system_id(system_id)
            parsed_start = parse_iso_date(start_date)
            parsed_end = parse_iso_date(end_date)
            if parsed_start and parsed_end and parsed_start > parsed_end:
                raise ValueError("A data inicial não pode ser posterior à data final.")
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

        store = SQLiteStore(Path(app.config["DATABASE"]))
        try:
            metadata, history, _ = store.load(system_id)
        except ValueError as exc:
            return jsonify(error=str(exc)), 404

        tests = HistoryManager.build_test_histories(
            history,
            query=query,
            start_date=parsed_start.isoformat() if parsed_start else None,
            end_date=parsed_end.isoformat() if parsed_end else None,
            system_version=version,
        )
        return jsonify(
            system={"id": metadata["id"], "name": metadata["name"]},
            filters={
                "test": query or None,
                "start_date": parsed_start.isoformat() if parsed_start else None,
                "end_date": parsed_end.isoformat() if parsed_end else None,
                "version": version,
            },
            tests=tests,
        )

    def _load_system(system_id: str):
        """Load one system or produce the matching JSON error response."""
        try:
            SQLiteStore.validate_system_id(system_id)
        except ValueError as exc:
            return None, (jsonify(error=str(exc)), 400)
        store = SQLiteStore(Path(app.config["DATABASE"]))
        try:
            return (store, *store.load(system_id)), None
        except ValueError as exc:
            return None, (jsonify(error=str(exc)), 404)

    @app.get("/public/api/systems/<system_id>/insights")
    def public_system_insights(system_id: str):
        loaded, error = _load_system(system_id)
        if error:
            return error
        store, metadata, history, _ = loaded
        if not history:
            return jsonify(error="O sistema ainda não tem execuções."), 404
        triage = store.triage(system_id)
        insights = system_insights(metadata, history, triage=triage)
        latest = history[-1]
        failing = [
            {**{key: test.get(key) for key in ("stable_id", "test_name", "suite_name", "message")},
             "triage": triage.get(str(test.get("stable_id"))),
             "quarantined": str(test.get("stable_id")) in (metadata.get("quarantine") or {})}
            for test in latest.tests if test.get("status") == "FAIL"
        ]
        return jsonify(
            system={"id": metadata["id"], "name": metadata["name"]},
            latest=_execution_summary(latest),
            insights=insights,
            failing=failing,
            categories=FAILURE_CATEGORIES,
        )

    @app.get("/public/api/systems/<system_id>/executions")
    def public_system_executions(system_id: str):
        loaded, error = _load_system(system_id)
        if error:
            return error
        _, metadata, history, _ = loaded
        return jsonify(
            system={"id": metadata["id"], "name": metadata["name"]},
            executions=[_execution_summary(entry) for entry in reversed(history)],
        )

    @app.get("/public/api/systems/<system_id>/compare")
    def public_system_compare(system_id: str):
        loaded, error = _load_system(system_id)
        if error:
            return error
        _, _, history, _ = loaded
        if len(history) < 2:
            return jsonify(error="São necessárias ao menos duas execuções para comparar."), 400

        def pick(execution_key: str, version_key: str, default):  # noqa: ANN001
            execution_id = request.args.get(execution_key, "").strip()
            version = request.args.get(version_key, "").strip()
            if execution_id:
                matches = [entry for entry in history if entry.execution_id == execution_id]
                if not matches:
                    # Aceita um prefixo do hash (como os 8 caracteres exibidos) se for único.
                    matches = [entry for entry in history
                               if entry.execution_id.startswith(execution_id)]
                if len(matches) != 1:
                    raise LookupError(f"Execução não encontrada ou ambígua: {execution_id}")
                return matches[0]
            if version:
                matches = [entry for entry in history if entry.system_version == version]
                if not matches:
                    raise LookupError(f"Nenhuma execução da versão {version}.")
                return matches[-1]
            return default

        try:
            target = pick("target", "target_version", history[-1])
            default_base = next(
                (entry for entry in reversed(history)
                 if entry.execution_id != target.execution_id
                 and (entry.timestamp, entry.execution_id) < (target.timestamp, target.execution_id)),
                history[0],
            )
            base = pick("base", "base_version", default_base)
        except LookupError as exc:
            return jsonify(error=str(exc)), 404
        if base.execution_id == target.execution_id:
            return jsonify(error="Escolha duas execuções diferentes."), 400
        return jsonify(compare_executions(base, target))

    def _current_bundle(system_id: str, execution_id: str) -> Path:
        """Folder of the system's current execution, or 404 if it is not current."""
        try:
            SQLiteStore.validate_system_id(system_id)
            metadata, _, directory = SQLiteStore(Path(app.config["DATABASE"])).load(system_id)
        except ValueError:
            abort(404)
        if not execution_id or metadata["current_execution_id"] != execution_id:
            abort(404)
        return directory

    @app.get("/public/reports/<system_id>")
    def public_report(system_id):
        store = SQLiteStore(Path(app.config["DATABASE"]))
        try:
            fingerprint = store.report_fingerprint(system_id)
        except ValueError as exc:
            abort(404, description=str(exc))
        now = time.monotonic()
        html = report_cache.get(system_id, fingerprint, now)
        if html is None:
            try:
                metadata, history, directory = store.load(system_id)
                data = store.report_data(
                    metadata,
                    history,
                    directory,
                    "Relatório de Execução — Testes BDD",
                )
                current_id = metadata["current_execution_id"]
                links: dict[str, Any] = {
                    "system_id": system_id,
                    "triage_url": f"/#qualidade={system_id}",
                    "downloads": [],
                }
                prefix = None
                if current_id:
                    base = f"/public/reports/{system_id}"
                    prefix = f"{base}/evidence/{current_id}/"
                    for name, (folder, filename, label) in _DOWNLOADABLE_FILES.items():
                        if (directory / folder / filename).is_file():
                            links["downloads"].append(
                                {"label": label, "url": f"{base}/files/{current_id}/{name}"})
                html = ReportRenderer(
                    directory / "results", artifact_url_prefix=prefix,
                ).render_html(data, main_max_width=1320, links=links)
            except ValueError as exc:
                abort(404, description=str(exc))
            report_cache.put(system_id, fingerprint, now, html)
        return Response(html, mimetype="text/html", headers={"Cache-Control": "no-store"})

    @app.get("/public/reports/<system_id>/evidence/<execution_id>/<path:relpath>")
    def public_report_evidence(system_id: str, execution_id: str, relpath: str):
        results = (_current_bundle(system_id, execution_id) / "results").resolve()
        target = (results / relpath).resolve()
        if results not in target.parents or not target.is_file():
            abort(404)
        mime, _ = mimetypes.guess_type(target.name)
        # Só imagens e vídeos: nada que o navegador execute.
        if not mime or not mime.startswith(("image/", "video/")) or mime == "image/svg+xml":
            abort(404)
        return send_file(target, mimetype=mime, max_age=86400, conditional=True)

    @app.get("/public/reports/<system_id>/files/<execution_id>/<name>")
    def public_report_file(system_id: str, execution_id: str, name: str):
        if name not in _DOWNLOADABLE_FILES:
            abort(404)
        folder, filename, _ = _DOWNLOADABLE_FILES[name]
        target = _current_bundle(system_id, execution_id) / folder / filename
        if not target.is_file():
            abort(404)
        # Sempre como anexo: o log.html do Robot nunca roda nesta origem.
        return send_file(target, as_attachment=True, download_name=f"{system_id}-{name}",
                         max_age=86400, conditional=True)

    @app.route("/public/api/pdf", methods=["GET", "POST"])
    def public_generate_custom_pdf():
        if request.method == "POST":
            if (request.content_length or 0) > _MAX_PUBLIC_PDF_REQUEST_BYTES:
                return jsonify(error="A requisição para PDF excede 64 KiB."), 413
            try:
                body = request.stream.read(_MAX_PUBLIC_PDF_REQUEST_BYTES + 1)
                if len(body) > _MAX_PUBLIC_PDF_REQUEST_BYTES:
                    return jsonify(error="A requisição para PDF excede 64 KiB."), 413
                data = json.loads(body or b"{}")
            except (UnicodeDecodeError, json.JSONDecodeError):
                return jsonify(error="Corpo JSON inválido."), 400
            if not isinstance(data, dict):
                return jsonify(error="Corpo JSON inválido."), 400
            system_ids = data.get("systems")
            sections = data.get("sections")
            title = data.get("title") or "Relatório de Testes Automatizados"
        else:
            if len(request.query_string) > _MAX_PUBLIC_PDF_REQUEST_BYTES:
                return jsonify(error="A requisição para PDF excede 64 KiB."), 413
            system_ids_param = request.args.get("systems", "").strip()
            system_ids = [s.strip() for s in system_ids_param.split(",") if s.strip()] if system_ids_param else None
            sections_param = request.args.get("sections", "").strip()
            sections = [s.strip() for s in sections_param.split(",") if s.strip()] if sections_param else None
            title = request.args.get("title") or "Relatório de Testes Automatizados"

        from core.pdf_summary import collect_systems_data, render_custom_pdf
        if not isinstance(title, str) or len(title) > _MAX_PUBLIC_PDF_TITLE_LENGTH:
            return jsonify(error="O título deve ter até 200 caracteres."), 400
        if system_ids is not None and (
            not isinstance(system_ids, list)
            or not system_ids
            or len(system_ids) > _MAX_PUBLIC_PDF_SYSTEMS
            or any(not isinstance(system_id, str) for system_id in system_ids)
        ):
            return jsonify(error="Selecione no máximo 10 sistemas válidos."), 400
        allowed_sections = {"executive", "distribution", "suites", "failures", "history", "slowest"}
        if sections is not None and (
            not isinstance(sections, list)
            or not sections
            or len(sections) > len(allowed_sections)
            or any(not isinstance(section, str) or section.strip().lower() not in allowed_sections
                   for section in sections)
        ):
            return jsonify(error="Uma ou mais seções são inválidas."), 400

        if system_ids is not None:
            try:
                for system_id in system_ids:
                    SQLiteStore.validate_system_id(system_id)
            except ValueError:
                return jsonify(error="Um ou mais identificadores de sistema são inválidos."), 400
            system_ids = list(dict.fromkeys(system_ids))

        client = request.remote_addr or "unknown"
        min_interval = float(app.config.get("PDF_RATE_LIMIT_SECONDS", _PUBLIC_PDF_MIN_INTERVAL_SECONDS))
        timestamp = time.monotonic()
        if min_interval > 0:
            with pdf_rate_lock:
                expired = [address for address, previous in pdf_last_request.items()
                           if timestamp - previous >= min_interval]
                for address in expired:
                    pdf_last_request.pop(address, None)
                previous = pdf_last_request.get(client)
                if previous is not None and timestamp - previous < min_interval:
                    return jsonify(error="Aguarde antes de solicitar outro PDF."), 429
        if not pdf_generation_lock.acquire(blocking=False):
            return jsonify(error="Já existe uma geração de PDF em andamento."), 429
        try:
            store = SQLiteStore(Path(app.config["DATABASE"]))
            if system_ids is None:
                system_ids = [metadata["id"] for metadata, history, _ in store.systems() if history]
                if len(system_ids) > _MAX_PUBLIC_PDF_SYSTEMS:
                    return jsonify(error="Selecione até 10 sistemas para gerar o PDF."), 400
            systems = collect_systems_data(store, system_ids)
            if not systems:
                return jsonify(error="Nenhum sistema com histórico encontrado."), 404

            temp_dir = tempfile.TemporaryDirectory(prefix="robot-report-pdf-")
            pdf_path = Path(temp_dir.name) / "relatorio_testes.pdf"
            render_custom_pdf(systems, pdf_path, title=title, sections=sections)

            if min_interval > 0:
                with pdf_rate_lock:
                    pdf_last_request[client] = time.monotonic()
                    if len(pdf_last_request) > 1024:
                        oldest = sorted(pdf_last_request, key=pdf_last_request.get)
                        for address in oldest[:len(pdf_last_request) - 1024]:
                            pdf_last_request.pop(address, None)

            response = send_file(
                pdf_path,
                as_attachment=True,
                download_name="relatorio_testes.pdf",
                mimetype="application/pdf",
            )
            response.call_on_close(temp_dir.cleanup)
            return response
        except Exception:
            app.logger.exception("Falha ao gerar PDF público")
            return jsonify(error="Erro ao gerar PDF."), 500
        finally:
            pdf_generation_lock.release()

    @app.route("/api/reports/pdf/custom", methods=["GET", "POST"])
    def api_generate_custom_pdf():
        return public_generate_custom_pdf()

    @app.get("/api/quality")
    def quality_state():
        system_id = request.args.get("system_id", "")
        loaded, error = _load_system(system_id)
        if error:
            return error
        store, metadata, history, _ = loaded
        triage = store.triage(system_id)
        quarantine = metadata.get("quarantine") or {}
        latest = history[-1] if history else None
        flaky = HistoryManager.detect_flaky_tests(history)
        return jsonify(
            system={"id": metadata["id"], "name": metadata["name"],
                    "automation_target": metadata.get("automation_target"),
                    "tests": latest.total if latest else 0},
            execution_id=latest.execution_id if latest else None,
            failing=[
                {**{key: test.get(key) for key in ("stable_id", "test_name", "suite_name", "message")},
                 "triage": triage.get(str(test.get("stable_id")))}
                for test in (latest.tests if latest else []) if test.get("status") == "FAIL"
            ],
            flaky=flaky,
            quarantine=sorted(quarantine.values(), key=lambda item: str(item["stable_id"])),
            categories=FAILURE_CATEGORIES,
        )

    def _quality_payload() -> dict[str, Any]:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            abort(400)
        return data

    @app.post("/api/quality/triage")
    def quality_triage():
        data = _quality_payload()
        store = SQLiteStore(Path(app.config["DATABASE"]))
        try:
            if data.get("remove"):
                store.remove_triage(data.get("system_id", ""), data.get("stable_id", ""))
                return jsonify(ok=True)
            triage = store.set_triage(
                data.get("system_id", ""),
                data.get("stable_id", ""),
                data.get("execution_id", ""),
                data.get("category", ""),
                owner=data.get("owner", ""),
                ticket=data.get("ticket", ""),
                comment=data.get("comment", ""),
            )
            return jsonify(triage=triage)
        except (TypeError, ValueError) as exc:
            return jsonify(error=str(exc)), 400

    @app.post("/api/quality/quarantine")
    def quality_quarantine():
        data = _quality_payload()
        try:
            SQLiteStore(Path(app.config["DATABASE"])).set_quarantine(
                data.get("system_id", ""),
                data.get("stable_id", ""),
                bool(data.get("quarantined")),
                reason=data.get("reason", ""),
                owner=data.get("owner", ""),
            )
            return jsonify(ok=True)
        except (TypeError, ValueError) as exc:
            return jsonify(error=str(exc)), 400

    @app.post("/api/quality/target")
    def quality_target():
        data = _quality_payload()
        try:
            SQLiteStore(Path(app.config["DATABASE"])).set_automation_target(
                data.get("system_id", ""), data.get("automation_target"),
            )
            return jsonify(ok=True)
        except (TypeError, ValueError) as exc:
            return jsonify(error=str(exc)), 400

    @app.post("/api/session")
    def session():
        return jsonify(database=str(app.config["DATABASE"]))

    @app.get("/api/state")
    def state():
        return jsonify(jobs.snapshot())

    @app.get("/api/systems")
    def systems():
        return jsonify(systems=catalog_systems(Path(app.config["DATABASE"])))

    @app.get("/api/overview")
    def overview():
        return jsonify(
            catalog_overview(
                Path(app.config["DATABASE"]),
                request.args.get("period", "30"),
            )
        )

    @app.get("/api/history")
    def history_entries():
        try:
            entries = list_history(
                Path(app.config["DATABASE"]),
                request.args.get("system_id", ""),
            )
            return jsonify(entries=entries)
        except (OSError, ValueError) as exc:
            return jsonify(error=str(exc)), 400

    @app.post("/api/history/remove")
    def remove_history_entry():
        data = request.get_json()
        if not isinstance(data, dict):
            abort(400)
        try:
            with jobs.lock:
                if jobs.active or jobs.closing:
                    return jsonify(
                        error="Aguarde a geração terminar antes de remover uma execução."
                    ), 409
                remove_history(
                    Path(app.config["DATABASE"]),
                    data.get("system_id"),
                    data.get("execution_id"),
                )
            return jsonify(ok=True)
        except (OSError, ValueError, TypeError) as exc:
            return jsonify(error=str(exc)), 400

    @app.get("/api/artifacts/orphans")
    def list_orphaned_artifacts():
        paths = orphaned_artifacts(Path(app.config["DATABASE"]))
        return jsonify(count=len(paths), paths=paths)

    @app.post("/api/artifacts/cleanup")
    def cleanup_orphaned_artifacts():
        with jobs.lock:
            if jobs.active or jobs.closing or imports.pending:
                return jsonify(error="Finalize importações antes de limpar arquivos órfãos."), 409
            paths = remove_orphans(Path(app.config["DATABASE"]))
        return jsonify(removed=len(paths), paths=paths)

    @app.post("/api/imports/preview")
    def preview_import():
        upload = request.files.get("file")
        if upload is None or not upload.filename:
            return jsonify(error="Selecione um arquivo ZIP."), 400
        try:
            return jsonify(imports.prepare_upload(upload.stream, upload.filename))
        except (OSError, ValueError) as exc:
            return jsonify(error=str(exc)), 400

    @app.post("/api/automation/imports")
    def automation_import():
        """Accept and queue a Robot results ZIP in one authenticated request."""
        upload = request.files.get("file")
        if upload is None or not upload.filename:
            return jsonify(error="Envie o ZIP no campo 'file'."), 400
        system_id = request.form.get("system_id", "").strip()
        name = request.form.get("system_name", "").strip()
        version = request.form.get("system_version", "").strip()
        prepared_data = None
        try:
            metadata = SQLiteStore.clean_execution_metadata({
                key: request.form.get(key) for key in EXECUTION_METADATA_FIELDS
            })
            if system_id:
                SQLiteStore.validate_system_id(system_id)
            if len(name) > 200 or len(version) > 200:
                raise ValueError("Nome e versão do sistema aceitam até 200 caracteres.")
            prepared_data = imports.prepare_upload(upload.stream, upload.filename)
            # Campos omitidos vêm do Metadata do Robot (System, System Id, Version).
            if prepared_data.get("system_from_metadata"):
                system_id = system_id or prepared_data["system_id"]
                name = name or prepared_data["system_name"]
            version = version or prepared_data.get("system_version") or ""
            missing = [label for label, value in (
                ("system_id", system_id), ("system_name", name), ("system_version", version),
            ) if not value]
            if missing:
                raise ValueError(
                    f"Informe {', '.join(missing)} no formulário ou defina o Metadata "
                    "System e Version na suíte raiz do Robot (ex.: robot --metadata "
                    "System:\"Portal\" --metadata Version:1.0)."
                )
            SQLiteStore.validate_system_id(system_id)
            if len(name) > 200 or len(version) > 200:
                raise ValueError("Nome e versão do sistema aceitam até 200 caracteres.")
            if not prepared_data.get("execution_date"):
                raise ValueError("O output.xml não contém a data de execução.")
            prepared = imports.consume_upload(prepared_data["upload_id"])
            source = {
                "path": prepared.results_dir,
                "archive_path": prepared.archive,
                "cleanup_dir": prepared.stage_dir,
                "system_id": system_id,
                "name": name,
                "system_version": version,
                # The parser returns a datetime object; the normal CLI derives
                # the canonical timestamp directly from output.xml.
                "execution_date": None,
                "metadata": metadata,
            }
            with jobs.lock:
                if jobs.active or jobs.closing:
                    shutil.rmtree(prepared.stage_dir, ignore_errors=True)
                    return jsonify(error="Já existe uma importação ativa ou o servidor está encerrando."), 409
                run_id = jobs.start([source], Path(app.config["DATABASE"]))
            return jsonify(import_id=run_id, status_url=f"/api/automation/imports/{run_id}"), 202
        except RuntimeError as exc:
            return jsonify(error=str(exc)), 409
        except (OSError, ValueError, TypeError) as exc:
            if prepared_data is not None:
                # Sem efeito se o worker já assumiu o upload.
                imports.discard_upload(prepared_data["upload_id"])
            return jsonify(error=str(exc)), 400

    @app.get("/api/automation/imports/<run_id>")
    def automation_import_status(run_id: str):
        status = jobs.status(run_id)
        if status is None:
            return jsonify(error="Importação inexistente ou expirada."), 404
        return jsonify(status)

    @app.post("/api/imports")
    def commit_import():
        data = request.get_json()
        if not isinstance(data, dict):
            abort(400)
        prepared = None
        try:
            system_id = data.get("system_id")
            name = data.get("system_name")
            version = data.get("system_version")
            SQLiteStore.validate_system_id(system_id)
            if not isinstance(name, str) or not name.strip():
                raise ValueError("Informe o nome do sistema e a versão do produto.")
            if not isinstance(version, str) or not version.strip():
                raise ValueError("Informe o nome do sistema e a versão do produto.")
            execution_date = data.get("execution_date")
            if not execution_date:
                raise ValueError("Informe a data e hora da execução.")
            prepared = imports.consume_upload(data.get("upload_id", ""))
            source = {
                "path": prepared.results_dir,
                "archive_path": prepared.archive,
                "cleanup_dir": prepared.stage_dir,
                "system_id": system_id,
                "name": name.strip(),
                "system_version": version.strip(),
                "execution_date": execution_date,
            }
            with jobs.lock:
                if jobs.active or jobs.closing:
                    raise RuntimeError("Já existe uma geração ativa ou o servidor está encerrando.")
                run_id = jobs.start([source], Path(app.config["DATABASE"]))
            return jsonify(run_id=run_id), 202
        except RuntimeError as exc:
            if prepared is not None:
                shutil.rmtree(prepared.stage_dir, ignore_errors=True)
            return jsonify(error=str(exc)), 409
        except (OSError, ValueError, TypeError) as exc:
            if prepared is not None:
                shutil.rmtree(prepared.stage_dir, ignore_errors=True)
            return jsonify(error=str(exc)), 400

    @app.post("/api/cancel")
    def cancel():
        data = request.get_json()
        if not isinstance(data, dict):
            abort(400)
        try:
            jobs.cancel(data.get("run_id"))
            return jsonify(ok=True), 202
        except RuntimeError as exc:
            return jsonify(error=str(exc)), 409

    @app.post("/api/shutdown")
    def shutdown():
        with jobs.lock:
            jobs.closing = True

        def stop():
            jobs.close()
            imports.close()
            app.config["STOP_SERVER"]()

        threading.Thread(target=stop, daemon=True).start()
        return jsonify(ok=True), 202

    return app
