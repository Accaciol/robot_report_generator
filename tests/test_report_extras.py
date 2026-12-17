"""Execution report details: parser tree, report insights, routes and cache."""
from __future__ import annotations

import re
import tempfile
import time
import unittest
from pathlib import Path

import robot

from core.import_service import ImportService
from core.report_insights import (duration_anomalies, failure_diff, feature_groups,
                                  rerun_commands, timeline)
from core.report_renderer import ReportRenderer
from core.sqlite_store import SQLiteStore
from core.web_app import create_app
from core.web_services import ReportCache
from core.xml_parser import RobotOutputParser
from models import HistoryEntry, ReportData, Status, SuiteResult, TestResult

SUITE = """*** Settings ***
Suite Setup       Preparar Ambiente
Suite Teardown    Log    Limpando ambiente

*** Test Cases ***
Compra aprovada
    [Tags]    smoke
    Given o carrinho tem 2 itens
    Then o pedido fica aprovado

Valor total confere
    [Tags]    critical
    [Setup]    Log    preparando teste
    ${total}=    Set Variable    150,00
    FOR    ${item}    IN    a    b
        Log    item ${item}
    END
    IF    $total == "150,00"
        Log    Total ok    WARN
    ELSE
        Fail    nunca
    END
    TRY
        Fail    erro esperado
    EXCEPT    erro esperado
        Log    capturado
    END
    Should Be Equal    ${total}    149,90

Mensagem multilinha
    Should Be Equal    linha1\\nlinha2\\nlinha3    linha1\\nlinhaX\\nlinha3

Cupom indisponivel
    Skip    Servico de cupons fora do ar

*** Keywords ***
Preparar Ambiente
    Log    Variavel opcional ausente    WARN

o carrinho tem 2 itens
    Log    <b>carrinho</b> ok    html=True

o pedido fica aprovado
    Log    Erro grave simulado    ERROR
"""

# 1x1 PNG.
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
)


def run_sample(directory: Path) -> Path:
    suite_dir = directory / "suite"
    suite_dir.mkdir(parents=True)
    (suite_dir / "checkout.robot").write_text(SUITE, encoding="utf-8")
    results = directory / "results"
    with open(directory / "robot.log", "w", encoding="utf-8") as stdout:
        robot.run(str(suite_dir), outputdir=str(results), stdout=stdout, stderr=stdout)
    return results


class SampleMixin:
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.results = run_sample(Path(cls._tmp.name))
        suites, stats = RobotOutputParser(str(cls.results / "output.xml")).parse()
        cls.data = ReportData(stats=stats, suites=suites, history=[], generated_at="2026-12-17 10:00")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def suite(self) -> SuiteResult:
        def find(suites):
            for suite in suites:
                if suite.tests:
                    return suite
                found = find(suite.suites)
                if found:
                    return found
        return find(self.data.suites)

    def find_test(self, name: str) -> TestResult:
        return next(t for t in self.suite().tests if t.name == name)


class TestParserTree(SampleMixin, unittest.TestCase):
    def test_suite_setup_and_teardown_are_kept(self):
        suite = self.suite()
        self.assertEqual([kw.kind for kw in suite.setup], ["SETUP"])
        self.assertEqual(suite.setup[0].name, "Preparar Ambiente")
        self.assertEqual([kw.kind for kw in suite.teardown], ["TEARDOWN"])
        self.assertTrue(suite.full_name.endswith("Checkout"))

    def test_control_structures_and_log_levels(self):
        test = self.find_test("Valor total confere")
        kinds = [kw.kind for kw in test.keywords]
        for kind in ("SETUP", "FOR", "IF", "ELSE", "TRY", "EXCEPT"):
            self.assertIn(kind, kinds)
        for_node = next(kw for kw in test.keywords if kw.kind == "FOR")
        self.assertEqual([child.kind for child in for_node.children], ["ITERATION", "ITERATION"])
        if_node = next(kw for kw in test.keywords if kw.kind == "IF")
        levels = [m.level for child in if_node.children for m in child.log]
        self.assertIn("WARN", levels)
        # O passo que falhou é o último, não o TRY tratado.
        self.assertEqual(test.failed_step, "Should Be Equal")
        self.assertTrue(test.full_name.endswith("Valor total confere"))
        self.assertTrue(test.start_time)

    def test_html_log_messages_are_plain_text(self):
        test = self.find_test("Compra aprovada")
        texts = [m.text for kw in test.keywords for child in kw.children for m in child.log]
        self.assertIn("carrinho ok", texts)

    def test_skip_reason(self):
        self.assertEqual(self.find_test("Cupom indisponivel").message, "Servico de cupons fora do ar")


class TestReportInsights(SampleMixin, unittest.TestCase):
    def test_failure_diff_for_equal_and_multiline(self):
        diff = failure_diff("150,00 != 149,90")
        self.assertEqual(diff["type"], "equal")
        self.assertEqual(diff["left"], ["1", "50,0", "0"])
        self.assertEqual(diff["right"], ["1", "49,9", "0"])
        diff = failure_diff(self.find_test("Mensagem multilinha").message)
        self.assertEqual(diff["type"], "unified")
        kinds = {line["text"]: line["kind"] for line in diff["lines"]}
        self.assertEqual(kinds["-linha2"], "removed")
        self.assertEqual(kinds["+linhaX"], "added")
        self.assertIsNone(failure_diff("Element not found"))

    def test_rerun_commands_quote_full_names(self):
        commands = rerun_commands(self.data.suites)
        self.assertEqual(commands["count"], 2)
        self.assertIn("--rerunfailed output.xml", commands["rerunfailed"])
        self.assertIn('--test "', commands["by_test"])
        self.assertIn("Mensagem multilinha", commands["by_test"])

    def test_timeline_and_features(self):
        data = timeline(self.data.suites)
        self.assertEqual(len(data["rows"]), 4)
        self.assertTrue(all(row["start"] >= 0 for row in data["rows"]))
        features = feature_groups(self.data.suites)
        self.assertEqual(features[0]["health"], "critical")
        self.assertEqual(features[0]["failed"], 2)

    def test_duration_anomalies_need_history(self):
        test = TestResult(name="T", suite_name="S", status=Status.PASS, elapsed_s=10.0)
        entry = lambda e: HistoryEntry(timestamp="2026-12-01T10:00:00", total=1, passed=1, failed=0,
                                       skipped=0, elapsed_s=1, pass_rate=100,
                                       tests=[{"stable_id": "S::T", "status": "PASS", "elapsed_s": e}])
        self.assertEqual(duration_anomalies([entry(1.0)] * 2, [test]), {})
        result = duration_anomalies([entry(1.0), entry(2.0), entry(3.0)], [test])
        self.assertTrue(result["S::T"]["slow"])
        self.assertEqual(result["S::T"]["median_s"], 2.0)

    def test_rendered_report_contains_new_sections(self):
        html = ReportRenderer(self.results).render_html(self.data)
        for fragment in ('class="kind-badge"', "Suíte · Setup", "Motivo do SKIP", "diff-pair",
                         "Avisos e erros do log", "Rodar de novo só as falhas", "Resumo da execução",
                         'role="tablist"', 'aria-expanded="false"', "exportCsv", "printReport",
                         "feature-pill feature-critical"):
            self.assertIn(fragment, html)
        # Sem sistema no catálogo não há link de triagem nem downloads.
        self.assertNotIn("Classificar", html)
        self.assertNotIn("Arquivos originais", html)
        # Conteúdo do log continua escapado.
        self.assertNotIn("<b>carrinho</b>", html)
        # Botões dentro do título da árvore precisam deixar o clique chegar ao
        # tratador global (histórico, copiar link); a árvore ignora esses cliques.
        self.assertNotIn('onclick="event.stopPropagation()"', html)
        self.assertIn('onclick="toggleNode(this, event)"', html)


class TestReportCache(unittest.TestCase):
    def test_fingerprint_ttl_and_size_limit(self):
        cache = ReportCache(ttl=10, max_bytes=10)
        cache.put("a", "f1", 0, "12345")
        self.assertEqual(cache.get("a", "f1", 5), "12345")
        self.assertIsNone(cache.get("a", "f2", 5))
        cache.put("a", "f1", 0, "12345")
        self.assertIsNone(cache.get("a", "f1", 11))
        cache.put("a", "f", 0, "123456")
        cache.put("b", "f", 0, "123456")
        self.assertIsNone(cache.get("a", "f", 1))
        self.assertEqual(cache.get("b", "f", 1), "123456")


class TestReportRoutes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        results = run_sample(root / "sample")
        (results / "shot.png").write_bytes(PNG)
        (results / "page.html").write_text("<script>alert(1)</script>", encoding="utf-8")
        (results / "icon.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
        (root / "secret.png").write_bytes(PNG)
        self.database = root / "db.sqlite3"
        self.app = create_app({"TESTING": True, "DATABASE": self.database})
        self.addCleanup(self.app.extensions["jobs"].close)
        self.addCleanup(self.app.extensions["imports"].close)
        imports = ImportService(self.database)
        self.addCleanup(imports.close)
        imports.import_source(results, "checkout", "Checkout", "1.0")
        self.client = self.app.test_client()
        self.store = SQLiteStore(self.database)
        metadata, _, _ = self.store.load("checkout")
        self.execution = metadata["current_execution_id"]

    def test_report_links_downloads_and_triage(self):
        response = self.client.get("/public/reports/checkout")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn(f"/public/reports/checkout/files/{self.execution}/output.xml", html)
        self.assertIn("/#qualidade=checkout&amp;teste=", html)
        self.assertIn("allow-modals", response.headers["Content-Security-Policy"])

    def test_file_route_serves_only_known_files_as_attachment(self):
        base = f"/public/reports/checkout/files/{self.execution}"
        response = self.client.get(f"{base}/log.html")
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response.headers["Content-Disposition"])
        self.assertIn("max-age=86400", response.headers["Cache-Control"])
        response.close()
        self.assertEqual(self.client.get(f"{base}/page.html").status_code, 404)
        self.assertEqual(self.client.get("/public/reports/checkout/files/outra/output.xml").status_code, 404)

    def test_evidence_route_limits_type_and_path(self):
        base = f"/public/reports/checkout/evidence/{self.execution}"
        response = self.client.get(f"{base}/shot.png")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/png")
        response.close()
        for path in ("page.html", "icon.svg", "output.xml", "../../secret.png",
                     "%2e%2e/%2e%2e/secret.png", "missing.png"):
            self.assertEqual(self.client.get(f"{base}/{path}").status_code, 404, path)
        self.assertEqual(self.client.get("/public/reports/checkout/evidence/velha/shot.png").status_code, 404)

    def test_report_cache_is_invalidated_by_triage(self):
        first = self.client.get("/public/reports/checkout").get_data(as_text=True)
        cache = self.app.extensions["report_cache"]
        fingerprint = self.store.report_fingerprint("checkout")
        self.assertEqual(cache.get("checkout", fingerprint, time.monotonic()), first)
        stable_id = re.search(r'data-stable-id="([^"]+Valor total confere)"', first).group(1)
        self.store.set_triage("checkout", stable_id, self.execution, "environment", owner="Equipe QA")
        self.assertNotEqual(self.store.report_fingerprint("checkout"), fingerprint)
        second = self.client.get("/public/reports/checkout").get_data(as_text=True)
        self.assertIn("Equipe QA", second)
        self.assertNotIn("Equipe QA", first)


if __name__ == "__main__":
    unittest.main()
