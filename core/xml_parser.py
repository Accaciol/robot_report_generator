"""Extração de dados do output.xml do Robot Framework.

Responsabilidade única: transformar a árvore nativa do Robot
(robot.result.ExecutionResult) nas dataclasses definidas em models.py.
Nenhuma lógica de histórico ou de renderização deve entrar aqui.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from datetime import datetime
from html import unescape
from pathlib import Path

from robot.api import ExecutionResult
from robot.result.visitor import ResultVisitor

from models import (
    Artifact,
    ExecutionStats,
    KeywordResult,
    LogMessage,
    Status,
    SuiteResult,
    TestResult,
)

logger = logging.getLogger(__name__)

# Prefixos usados para reconhecer passos Gherkin a partir do nome da keyword.
# Funciona tanto com robotframework-robotbdd quanto com o padrão nativo do
# Robot Framework (Given/When/Then/And/But no início do nome da keyword).
_GHERKIN_PREFIXES = ("given ", "when ", "then ", "and ", "but ")

# BrowserLibrary/SeleniumLibrary embutem evidências como HTML bruto nas
# mensagens de log (ex.: '*HTML* <img src="screenshot.png">').
_IMG_RE = re.compile(r'<img\b[^>]*?\bsrc\s*=\s*["\']([^"\']+)', re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_SPACES_RE = re.compile(r"\s{2,}")
# Limites para o log embutido no HTML não crescer sem controle.
MAX_LOG_MESSAGES_PER_KEYWORD = 30
MAX_LOG_MESSAGE_CHARS = 2000
_VIDEO_RE = re.compile(r'<a\b[^>]*?\bhref\s*=\s*["\']([^"\']+\.(?:webm|mp4)(?:\?[^"\']*)?)', re.IGNORECASE)


def _status_from(value: str) -> Status:
    try:
        return Status(value)
    except ValueError:
        return Status.NOT_RUN


def _extract_gherkin_step(kw_name: str) -> str | None:
    lowered = kw_name.strip().lower()
    if lowered.startswith(_GHERKIN_PREFIXES):
        return kw_name.strip()
    return None


def _extract_artifacts(messages: list[str]) -> list[Artifact]:
    artifacts: list[Artifact] = []
    seen: set[tuple[str, str]] = set()
    for msg in messages:
        msg = unescape(msg)
        for m in _IMG_RE.finditer(msg):
            path = m.group(1)
            if ("image", path) not in seen:
                artifacts.append(Artifact(kind="image", original_path=path))
                seen.add(("image", path))
        for m in _VIDEO_RE.finditer(msg):
            path = m.group(1)
            if ("video", path) not in seen:
                artifacts.append(Artifact(kind="video", original_path=path))
                seen.add(("video", path))
    return artifacts


def _start_iso(item) -> str:  # noqa: ANN001 - objeto nativo do Robot
    """Start time as ISO text for Robot 7 (datetime) and Robot 6 (string)."""
    value = getattr(item, "start_time", None) or getattr(item, "starttime", None)
    if not value or value == "N/A":
        return ""
    if hasattr(value, "isoformat"):
        return value.isoformat(timespec="milliseconds")
    for fmt in ("%Y%m%d %H:%M:%S.%f", "%Y%m%d %H:%M:%S"):
        try:
            return datetime.strptime(str(value), fmt).isoformat(timespec="milliseconds")
        except ValueError:
            continue
    return ""


def _plain_text(message: str, is_html: bool) -> str:
    """Text shown in the report log; HTML is never rendered as markup."""
    text = message or ""
    if is_html:
        text = unescape(_TAG_RE.sub(" ", text))
        text = " ".join(text.split())
    if len(text) > MAX_LOG_MESSAGE_CHARS:
        text = text[:MAX_LOG_MESSAGE_CHARS] + "…"
    return text


def _control_name(item, kind: str) -> str:  # noqa: ANN001
    if kind in ("ITERATION",):
        assign = getattr(item, "assign", None) or getattr(item, "variables", None) or {}
        if assign:
            return ", ".join(f"{key} = {value}" for key, value in dict(assign).items())
        return "Iteração"
    if kind == "GROUP":
        return f"GROUP {getattr(item, 'name', '')}".strip()
    try:
        text = str(item)
    except Exception:  # representação inesperada de uma versão do Robot
        text = kind
    if text.startswith("robot."):
        text = kind
    return _SPACES_RE.sub("  ", text).strip() or kind


def _iter_keywords(suites: list[SuiteResult]):
    for suite in suites:
        for test in suite.tests:
            yield from _iter_keyword_nodes(test.keywords)
        yield from _iter_keywords(suite.suites)


def _iter_tests(suites: list[SuiteResult]):
    for suite in suites:
        yield from suite.tests
        yield from _iter_tests(suite.suites)


def _iter_keyword_nodes(keywords: list[KeywordResult]):
    for keyword in keywords:
        yield keyword
        yield from _iter_keyword_nodes(keyword.children)


class _CollectorVisitor(ResultVisitor):
    """Percorre a árvore de resultado do Robot e monta as dataclasses.

    Usa o padrão Visitor nativo do robot.result, o que evita reimplementar
    a navegação recursiva de suites/tests/keywords.
    """

    def __init__(self) -> None:
        self.root_suites: list[SuiteResult] = []
        self._suite_stack: list[SuiteResult] = []
        self._test_stack: list[TestResult] = []
        self._kw_stack: list[KeywordResult] = []
        self.parse_errors: list[str] = []
        self.execution_start = None

    # ---- Suites -------------------------------------------------------
    def start_suite(self, suite) -> None:  # noqa: ANN001 - tipo nativo do Robot
        if not self._suite_stack:
            self.execution_start = getattr(suite, "start_time", None) or getattr(suite, "starttime", None)
        node = SuiteResult(
            name=suite.name,
            doc=suite.doc or "",
            source=str(suite.source or ""),
            status=str(getattr(suite, "status", "") or ""),
            message=str(getattr(suite, "message", "") or ""),
            full_name=str(getattr(suite, "full_name", None) or getattr(suite, "longname", "") or ""),
        )
        if self._suite_stack:
            self._suite_stack[-1].suites.append(node)
        else:
            self.root_suites.append(node)
        self._suite_stack.append(node)

    def end_suite(self, suite) -> None:  # noqa: ANN001
        self._suite_stack.pop()

    # ---- Tests ----------------------------------------------------------
    def start_test(self, test) -> None:  # noqa: ANN001
        node = TestResult(
            name=test.name,
            status=_status_from(str(getattr(test, "status", "NOT RUN"))),
            suite_name=self._suite_stack[-1].name if self._suite_stack else "",
            doc=test.doc or "",
            tags=list(test.tags),
            elapsed_s=self._safe_elapsed(test),
            full_name=str(getattr(test, "full_name", None) or getattr(test, "longname", "") or test.name),
            start_time=_start_iso(test),
        )
        if not self._suite_stack:
            self.parse_errors.append(f"Teste '{test.name}' fora de qualquer suíte.")
            return
        self._suite_stack[-1].tests.append(node)
        self._test_stack.append(node)

    def end_test(self, test) -> None:  # noqa: ANN001
        if not self._test_stack:
            return
        node = self._test_stack.pop()
        node.message = getattr(test, "message", "") or ""
        steps = [k for k in node.keywords if k.kind == "KEYWORD"]
        node.gherkin_steps = [k.gherkin_step for k in steps if k.gherkin_step]
        if node.is_failed:
            failed_kw = next(
                (k for k in steps if k.status == Status.FAIL and k.gherkin_step),
                None,
            )
            if failed_kw:
                node.failed_step = failed_kw.gherkin_step
            elif node.gherkin_steps:
                node.failed_step = node.gherkin_steps[-1]
            else:
                # O último nó com falha é o que derrubou o teste; um TRY que
                # falhou antes pode ter sido tratado por EXCEPT.
                failed_any = next((k for k in reversed(node.keywords) if k.status == Status.FAIL), None)
                node.failed_step = failed_any.name if failed_any else None

    # ---- Keywords ---------------------------------------------------------
    def _attach(self, node: KeywordResult) -> None:
        """Place a keyword or control node under its parent in the tree."""
        if self._kw_stack:
            self._kw_stack[-1].children.append(node)
        elif self._test_stack:
            self._test_stack[-1].keywords.append(node)
        elif self._suite_stack:
            # Setup e teardown de suíte ficam fora de qualquer teste.
            suite = self._suite_stack[-1]
            (suite.teardown if node.kind == "TEARDOWN" else suite.setup).append(node)
        self._kw_stack.append(node)

    def start_keyword(self, keyword) -> None:  # noqa: ANN001
        kind = str(getattr(keyword, "type", "KEYWORD") or "KEYWORD").upper()
        node = KeywordResult(
            name=getattr(keyword, "name", None) or getattr(keyword, "kwname", "") or "",
            status=_status_from(str(getattr(keyword, "status", "NOT RUN"))),
            doc=getattr(keyword, "doc", "") or "",
            args=[str(a) for a in getattr(keyword, "args", [])],
            elapsed_s=self._safe_elapsed(keyword),
            kind=kind if kind in ("SETUP", "TEARDOWN") else "KEYWORD",
        )
        node.gherkin_step = _extract_gherkin_step(node.name) if node.kind == "KEYWORD" else None
        self._attach(node)

    def end_keyword(self, keyword) -> None:  # noqa: ANN001
        self._pop_node()

    def _pop_node(self) -> None:
        if not self._kw_stack:
            return
        node = self._kw_stack.pop()
        node.artifacts = _extract_artifacts(node.messages)

    # ---- Estruturas de controle (FOR, IF, TRY, WHILE, GROUP, VAR…) -----
    def _start_control(self, item, kind: str | None = None) -> None:  # noqa: ANN001
        kind = (kind or str(getattr(item, "type", "") or "")).upper() or "CONTROL"
        node = KeywordResult(
            name=_control_name(item, kind),
            status=_status_from(str(getattr(item, "status", "NOT RUN"))),
            elapsed_s=self._safe_elapsed(item),
            kind=kind,
        )
        self._attach(node)

    def start_for(self, for_) -> None:  # noqa: ANN001
        self._start_control(for_, "FOR")

    def end_for(self, for_) -> None:  # noqa: ANN001
        self._pop_node()

    def start_for_iteration(self, iteration) -> None:  # noqa: ANN001
        self._start_control(iteration, "ITERATION")

    def end_for_iteration(self, iteration) -> None:  # noqa: ANN001
        self._pop_node()

    def start_while(self, while_) -> None:  # noqa: ANN001
        self._start_control(while_, "WHILE")

    def end_while(self, while_) -> None:  # noqa: ANN001
        self._pop_node()

    def start_while_iteration(self, iteration) -> None:  # noqa: ANN001
        self._start_control(iteration, "ITERATION")

    def end_while_iteration(self, iteration) -> None:  # noqa: ANN001
        self._pop_node()

    # IF/TRY raiz não viram nós: os ramos (IF, ELSE, EXCEPT…) já os descrevem.
    def start_if_branch(self, branch) -> None:  # noqa: ANN001
        self._start_control(branch)

    def end_if_branch(self, branch) -> None:  # noqa: ANN001
        self._pop_node()

    def start_try_branch(self, branch) -> None:  # noqa: ANN001
        self._start_control(branch)

    def end_try_branch(self, branch) -> None:  # noqa: ANN001
        self._pop_node()

    def start_group(self, group) -> None:  # noqa: ANN001
        self._start_control(group, "GROUP")

    def end_group(self, group) -> None:  # noqa: ANN001
        self._pop_node()

    def start_var(self, var) -> None:  # noqa: ANN001
        self._start_control(var, "VAR")

    def end_var(self, var) -> None:  # noqa: ANN001
        self._pop_node()

    def start_return(self, return_) -> None:  # noqa: ANN001
        self._start_control(return_, "RETURN")

    def end_return(self, return_) -> None:  # noqa: ANN001
        self._pop_node()

    def start_error(self, error) -> None:  # noqa: ANN001
        self._start_control(error, "ERROR")

    def end_error(self, error) -> None:  # noqa: ANN001
        self._pop_node()

    def visit_message(self, message) -> None:  # noqa: ANN001
        if self._kw_stack:
            try:
                raw_text = getattr(message, "message", None) or getattr(message, "text", None) or ""
                is_html = bool(getattr(message, "html", False))
                message_text = unescape(raw_text) if is_html and raw_text else raw_text
                node = self._kw_stack[-1]
                node.messages.append(str(message_text))
                text = _plain_text(str(raw_text), is_html)
                if text and len(node.log) < MAX_LOG_MESSAGES_PER_KEYWORD:
                    node.log.append(LogMessage(
                        level=str(getattr(message, "level", "INFO") or "INFO").upper(),
                        text=text,
                    ))
            except Exception:  # mensagem malformada não deve derrubar o parsing
                logger.debug("Mensagem de log ignorada por formato inesperado.")

    @staticmethod
    def _safe_elapsed(item) -> float:  # noqa: ANN001
        try:
            if hasattr(item, "elapsed_time") and item.elapsed_time is not None and hasattr(item.elapsed_time, "total_seconds"):
                return round(item.elapsed_time.total_seconds(), 4)
            return item.elapsedtime / 1000
        except Exception:
            return 0.0


# Metadata da suíte raiz (``robot --metadata Nome:valor`` ou ``Metadata`` no
# __init__.robot) reconhecido na importação. As chaves são comparadas sem
# acentos, maiúsculas ou pontuação: "Versão do produto" == "versao do produto".
SYSTEM_NAME_METADATA = ("system", "system name", "sistema", "application", "application name", "aplicacao")
SYSTEM_ID_METADATA = ("system id", "system identifier", "sistema id", "application id")
SYSTEM_VERSION_METADATA = (
    "version", "system version", "product version", "app version", "application version",
    "versao", "versao do produto", "versao do sistema",
)
EXECUTION_METADATA_ALIASES = {
    "branch": ("branch", "git branch", "source branch"),
    "commit": ("commit", "git commit", "commit id", "revision", "revisao"),
    "build_id": ("build", "build id", "build number", "pipeline run", "run id"),
    "build_url": ("build url", "pipeline url", "run url"),
    "environment": ("environment", "env", "ambiente"),
    "triggered_by": ("triggered by", "executed by", "executado por", "disparado por"),
}
# Valores padrão comuns em __init__.robot que significam "não informado"
# (já normalizados: "-" vira "" e "N/A" vira "n a").
METADATA_PLACEHOLDERS = {
    "", "n a", "na", "none", "null", "unknown", "desconhecida", "desconhecido",
    "nao informada", "nao informado",
}


class RobotOutputParser:
    """Fachada pública: output.xml -> (list[SuiteResult], ExecutionStats)."""

    def __init__(self, output_xml_path: str) -> None:
        self.output_xml_path = Path(output_xml_path)
        self.errors: list[str] = []
        self.execution_start = None
        self.environment: dict[str, str] = {}
        self.system_metadata: dict[str, str] = {}
        # True quando System/System Id vieram do Metadata (e não do nome da suíte).
        self.system_metadata_explicit = False
        self.product_version = ""
        self.execution_metadata: dict[str, str] = {}

    def parse(self) -> tuple[list[SuiteResult], ExecutionStats]:
        if not self.output_xml_path.exists():
            raise FileNotFoundError(f"output.xml não encontrado em: {self.output_xml_path}")

        try:
            result = ExecutionResult(str(self.output_xml_path))
        except Exception as exc:
            # Cobre XML corrompido, truncado (execução abortada) ou versão
            # de schema incompatível.
            logger.error("Falha ao carregar output.xml: %s", exc)
            raise ValueError(f"output.xml malformado ou incompatível: {exc}") from exc

        self.environment = {
            "generator": getattr(result, "generator", "") or "Robot Framework",
            "rpa": "Sim" if getattr(result, "rpa", False) else "Não",
        }

        # Robot Framework keeps suite metadata in output.xml. There is no
        # standard system identifier, so accept a few conventional metadata
        # labels and fall back to the root suite name as a user-editable hint.
        raw_metadata = getattr(result.suite, "metadata", {}) or {}
        metadata = {self._metadata_key(key): str(value).strip()
                    for key, value in raw_metadata.items()
                    if value is not None and self._meaningful(str(value))}
        explicit_name = self._first_metadata(metadata, *SYSTEM_NAME_METADATA)
        explicit_id = self._first_metadata(metadata, *SYSTEM_ID_METADATA)
        name = explicit_name or str(getattr(result.suite, "name", "") or "").strip()
        system_id = self._slug(explicit_id) if explicit_id else self._slug(name)
        self.system_metadata = {"system_name": name, "system_id": system_id}
        self.system_metadata_explicit = bool(explicit_name or explicit_id)
        self.product_version = self._first_metadata(metadata, *SYSTEM_VERSION_METADATA)
        self.execution_metadata = {
            field: value
            for field, aliases in EXECUTION_METADATA_ALIASES.items()
            if (value := self._first_metadata(metadata, *aliases))
        }

        visitor = _CollectorVisitor()
        try:
            result.visit(visitor)
        except Exception as exc:
            # Uma falha pontual (ex.: erro fatal de compilação em uma suíte)
            # não deve impedir o restante do relatório de ser gerado.
            logger.warning("Erro não fatal durante o parsing: %s", exc)
            visitor.parse_errors.append(str(exc))

        self.errors = visitor.parse_errors
        self.execution_start = (
            visitor.execution_start
            or getattr(result.suite, "start_time", None)
            or getattr(result.suite, "starttime", None)
        )

        try:
            total_stats = result.statistics.total
            stats = ExecutionStats(
                total=int(total_stats.total),
                passed=int(total_stats.passed),
                failed=int(total_stats.failed),
                skipped=int(getattr(total_stats, "skipped", 0)),
                elapsed_s=self._safe_suite_elapsed(result.suite),
                start_time=getattr(result.suite, "start_time", None) or getattr(result.suite, "starttime", None),
            )
        except Exception as exc:
            logger.warning("Não foi possível calcular estatísticas agregadas: %s", exc)
            self.errors.append(f"Estatísticas agregadas indisponíveis: {exc}")
            stats = self._stats_from_suites(visitor.root_suites)

        return visitor.root_suites, stats

    @staticmethod
    def _metadata_key(value: object) -> str:
        ascii_value = unicodedata.normalize("NFKD", str(value).casefold()).encode("ascii", "ignore").decode()
        return " ".join(re.sub(r"[^a-z0-9]+", " ", ascii_value).split())

    @classmethod
    def _meaningful(cls, value: str) -> bool:
        """Descarta variáveis não resolvidas (``${VERSION}``) e valores padrão vazios."""
        text = value.strip()
        return "${" not in text and cls._metadata_key(text) not in METADATA_PLACEHOLDERS and bool(text)

    @classmethod
    def _first_metadata(cls, metadata: dict[str, str], *keys: str) -> str:
        return next((metadata[cls._metadata_key(key)] for key in keys
                     if metadata.get(cls._metadata_key(key))), "")

    @staticmethod
    def _slug(value: str) -> str:
        ascii_value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower()
        slug = re.sub(r"[^a-z0-9]+", "-", ascii_value).strip("-")
        return slug or "sistema"

    @staticmethod
    def _safe_suite_elapsed(suite) -> float:  # noqa: ANN001
        try:
            if hasattr(suite, "elapsed_time") and suite.elapsed_time is not None and hasattr(suite.elapsed_time, "total_seconds"):
                return round(suite.elapsed_time.total_seconds(), 4)
            return suite.elapsedtime / 1000
        except Exception:
            return 0.0

    @staticmethod
    def _stats_from_suites(suites: list[SuiteResult]) -> ExecutionStats:
        """Fallback: recalcula estatísticas manualmente a partir das dataclasses
        já coletadas, usado se a API de Statistics do Robot falhar."""
        all_tests = [t for s in suites for t in s.all_tests]
        return ExecutionStats(
            total=len(all_tests),
            passed=sum(1 for t in all_tests if t.status == Status.PASS),
            failed=sum(1 for t in all_tests if t.status == Status.FAIL),
            skipped=sum(1 for t in all_tests if t.status == Status.SKIP),
            elapsed_s=sum(t.elapsed_s for t in all_tests),
        )
