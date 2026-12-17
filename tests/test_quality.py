import io
import sqlite3
import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from core.catalog_overview import overview
from core.history_manager import HistoryManager
from core.quality_insights import (
    application_indicators,
    compare_executions,
    effective_counts,
    failure_signature,
    failure_signatures,
    health,
    mean_time_to_repair,
    tag_stats,
)
from core.sqlite_store import SQLiteStore
from core.web_app import create_app
from core.web_jobs import JobManager
from models import ExecutionStats, HistoryEntry, Status, SuiteResult, TestResult

ROOT = Path(__file__).resolve().parent.parent
ORIGIN = "http://127.0.0.1:5000"
NOW = datetime(2026, 12, 17, 12, tzinfo=timezone.utc)


def snapshot(name, status, elapsed=1.0, message="", tags=()):
    test = {"stable_id": f"Suite::{name}", "suite_name": "Suite", "test_name": name,
            "status": status, "elapsed_s": elapsed, "artifacts": 0}
    if message:
        test["message"] = message
    if tags:
        test["tags"] = list(tags)
    return test


def entry(timestamp, tests, version="1.0", execution_id=None, elapsed=10.0):
    passed = sum(t["status"] == "PASS" for t in tests)
    failed = sum(t["status"] == "FAIL" for t in tests)
    skipped = sum(t["status"] == "SKIP" for t in tests)
    total = len(tests)
    return HistoryEntry(
        timestamp=timestamp, total=total, passed=passed, failed=failed, skipped=skipped,
        elapsed_s=elapsed, pass_rate=round(100 * passed / total, 2) if total else 0.0,
        tests=tests, execution_id=execution_id or f"exec-{timestamp}", system_version=version,
    )


def suites_for(statuses):
    tests = [TestResult(name=name, status=Status(status), suite_name="Suite",
                        message="boom" if status == "FAIL" else "", tags=["smoke"])
             for name, status in statuses.items()]
    suite = SuiteResult(name="Suite", tests=tests)
    stats = ExecutionStats(total=len(tests), passed=sum(t.status == Status.PASS for t in tests),
                           failed=sum(t.status == Status.FAIL for t in tests))
    return [suite], stats


class TestQualityInsights(unittest.TestCase):
    def test_failure_signature_groups_variable_parts(self):
        first = failure_signature("Element 'btn-123' not found after 5000 ms\nstack")
        second = failure_signature("Element 'btn-999' not found after 3000 ms")
        self.assertEqual(first, second)
        latest = entry("2026-12-10T10:00:00+00:00", [
            snapshot("A", "FAIL", message="Timeout after 30 s"),
            snapshot("B", "FAIL", message="Timeout after 45 s"),
            snapshot("C", "FAIL", message="Login failed"),
            snapshot("D", "PASS"),
        ])
        groups = failure_signatures(latest)
        self.assertEqual(groups[0]["count"], 2)
        self.assertEqual(len(groups), 2)

    def test_mttr_counts_closed_and_open_episodes(self):
        history = [
            entry("2026-12-01T10:00:00+00:00", [snapshot("A", "FAIL"), snapshot("B", "PASS")]),
            entry("2026-12-01T20:00:00+00:00", [snapshot("A", "FAIL"), snapshot("B", "FAIL")]),
            entry("2026-12-02T10:00:00+00:00", [snapshot("A", "PASS"), snapshot("B", "FAIL")]),
        ]
        result = mean_time_to_repair(history, now=NOW)
        self.assertEqual(result["episodes"], 1)
        self.assertEqual(result["mean_hours"], 24.0)
        self.assertEqual(result["open_failures"], 1)
        self.assertEqual(result["oldest_open_days"], 15.7)

    def test_compare_executions_classifies_changes(self):
        base = entry("2026-12-01T10:00:00+00:00", [
            snapshot("Keeps", "PASS", 2.0), snapshot("Breaks", "PASS"),
            snapshot("Fixed", "FAIL"), snapshot("Gone", "PASS"),
        ], execution_id="base")
        target = entry("2026-12-02T10:00:00+00:00", [
            snapshot("Keeps", "PASS", 6.0), snapshot("Breaks", "FAIL", message="erro"),
            snapshot("Fixed", "PASS"), snapshot("New", "PASS"),
        ], execution_id="target")
        result = compare_executions(base, target)
        self.assertEqual([t["test_name"] for t in result["new_failures"]], ["Breaks"])
        self.assertEqual([t["test_name"] for t in result["fixed"]], ["Fixed"])
        self.assertEqual([t["test_name"] for t in result["added"]], ["New"])
        self.assertEqual([t["test_name"] for t in result["removed"]], ["Gone"])
        self.assertEqual(result["slower"][0]["delta_s"], 4.0)

    def test_health_rules(self):
        limits = {"stale_days": 7, "warning_rate": 95, "critical_rate": 80}
        self.assertEqual(health(100, 100, 1, 0, 0, limits)["status"], "healthy")
        self.assertEqual(health(90, 90, 1, 0, 0, limits)["status"], "warning")
        self.assertEqual(health(100, 100, 1, 2, 0, limits)["status"], "warning")
        self.assertEqual(health(100, 100, 10, 0, 0, limits)["status"], "stale")
        critical = health(50, 100, 10, 0, 1, limits)
        self.assertEqual(critical["status"], "critical")
        self.assertTrue(any("Queda" in reason for reason in critical["reasons"]))

    def test_quarantine_is_excluded_from_effective_rate(self):
        latest = entry("2026-12-10T10:00:00+00:00", [snapshot("A", "PASS"), snapshot("B", "FAIL")])
        self.assertEqual(effective_counts(latest)["pass_rate"], 50.0)
        effective = effective_counts(latest, {"Suite::B"})
        self.assertEqual((effective["total"], effective["pass_rate"], effective["quarantined"]), (1, 100.0, 1))

    def test_flaky_detection_uses_recent_window(self):
        old_flips = [entry(f"2026-01-0{day}T10:00:00+00:00",
                           [snapshot("A", "FAIL" if day % 2 else "PASS")]) for day in range(1, 5)]
        stable = [entry(f"2026-02-{day:02d}T10:00:00+00:00", [snapshot("A", "PASS")])
                  for day in range(1, 6)]
        history = old_flips + stable
        self.assertEqual(HistoryManager.detect_flaky_tests(history, window=5), [])
        self.assertEqual(len(HistoryManager.detect_flaky_tests(history, window=None)), 1)
        with patch.dict("os.environ", {"ROBOT_REPORT_FLAKY_WINDOW": "5"}):
            self.assertEqual(HistoryManager.detect_flaky_tests(history), [])

    def test_tag_stats_marks_critical_tags(self):
        latest = entry("2026-12-10T10:00:00+00:00", [
            snapshot("A", "PASS", tags=["smoke"]), snapshot("B", "FAIL", tags=["smoke", "login"]),
        ])
        stats = {item["tag"]: item for item in tag_stats(latest)}
        self.assertTrue(stats["smoke"]["critical"])
        self.assertEqual(stats["smoke"]["pass_rate"], 50.0)
        self.assertFalse(stats["login"]["critical"])

    def test_application_indicators_report_inventory_and_coverage(self):
        history = [
            entry("2026-12-01T10:00:00+00:00", [snapshot("A", "PASS")]),
            entry("2026-12-15T10:00:00+00:00", [snapshot("A", "PASS"), snapshot("B", "PASS")]),
        ]
        indicators = application_indicators({"automation_target": 4, "quarantine": {}}, history, now=NOW)
        self.assertEqual(indicators["tests_added"], 1)
        self.assertEqual(indicators["coverage_pct"], 50.0)
        self.assertEqual(indicators["days_since_last"], 2.1)
        self.assertEqual(indicators["health"]["status"], "healthy")


class TestOverviewEvolution(unittest.TestCase):
    def systems(self):
        portal = [
            entry("2026-11-01T10:00:00+00:00", [snapshot("A", "PASS")]),
            entry("2026-12-02T10:00:00+00:00", [snapshot("A", "PASS"), snapshot("B", "PASS")]),
            entry("2026-12-09T10:00:00+00:00", [snapshot(n, "PASS") for n in "ABC"]),
        ]
        billing = [entry("2026-12-03T10:00:00+00:00", [snapshot("X", "FAIL")])]
        return [
            ({"id": "portal", "name": "Portal", "quarantine": {}}, portal, None),
            ({"id": "billing", "name": "Billing", "quarantine": {"Suite::X": {}}}, billing, None),
        ]

    def test_inventory_carries_forward_last_known_totals(self):
        result = overview(self.systems(), "30", now=NOW, granularity="week")
        self.assertEqual(
            [(p["date"], p["tests"]) for p in result["inventory"]],
            [("2026-11-30", 3), ("2026-12-07", 4)],
        )
        # Week of 30/11: portal had 2 tests and billing 1; week of 07/12: 3 + 1.
        result = overview(self.systems(), "30", now=NOW)
        # Daily: 02/12 only portal is known (2); billing appears on 03/12.
        self.assertEqual([p["tests"] for p in result["inventory"]], [2, 3, 4])
        self.assertEqual(result["indicators"]["tests_growth"], 2)
        self.assertEqual(result["indicators"]["quarantined_tests"], 1)

    def test_monthly_granularity_and_invalid_value(self):
        result = overview(self.systems(), "all", now=NOW, granularity="month")
        self.assertEqual([p["date"] for p in result["trend"]], ["2026-11-01", "2026-12-01"])
        self.assertEqual(result["trend"][1]["executions"], 3)
        with self.assertRaises(ValueError):
            overview(self.systems(), "30", now=NOW, granularity="year")

    def test_days_use_display_timezone(self):
        late = [({"id": "a", "name": "A", "quarantine": {}},
                 [entry("2026-12-10T01:30:00+00:00", [snapshot("A", "PASS")])], None)]
        with patch.dict("os.environ", {"ROBOT_REPORT_TIMEZONE": "America/Sao_Paulo"}):
            self.assertEqual(overview(late, "30", now=NOW)["trend"][0]["date"], "2026-12-09")
        with patch.dict("os.environ", {"ROBOT_REPORT_TIMEZONE": "UTC"}):
            self.assertEqual(overview(late, "30", now=NOW)["trend"][0]["date"], "2026-12-10")


class TestQualityStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.database = Path(self.tmp.name) / "history.sqlite3"
        self.store = SQLiteStore(self.database)

    def add(self, statuses, timestamp, execution_id, metadata=None):
        suites, stats = suites_for(statuses)
        return self.store.add_execution("portal", "Portal", "1.0", timestamp, suites, stats,
                                        execution_id, metadata=metadata)

    def test_metadata_message_and_tags_are_persisted(self):
        self.add({"A": "PASS", "B": "FAIL"}, "2026-12-01T10:00:00", "e1",
                 metadata={"branch": "main", "build_url": "https://ci.example/1", "commit": ""})
        latest = self.store.history("portal")[-1]
        self.assertEqual(latest.metadata, {"branch": "main", "build_url": "https://ci.example/1"})
        failing = next(t for t in latest.tests if t["status"] == "FAIL")
        self.assertEqual((failing["message"], failing["tags"]), ("boom", ["smoke"]))
        passing = next(t for t in latest.tests if t["status"] == "PASS")
        self.assertNotIn("message", passing)

    def test_invalid_metadata_is_rejected(self):
        with self.assertRaises(ValueError):
            self.add({"A": "PASS"}, "2026-12-01T10:00:00", "e1", metadata={"build_url": "javascript:x"})
        with self.assertRaises(ValueError):
            self.add({"A": "PASS"}, "2026-12-01T10:00:00", "e1", metadata={"unknown": "x"})

    def test_triage_expires_when_test_passes_again(self):
        self.add({"A": "FAIL", "B": "FAIL"}, "2026-12-01T10:00:00", "e1")
        self.store.set_triage("portal", "Suite::A", "e1", "product_bug", owner="Ana", ticket="BUG-1")
        self.store.set_triage("portal", "Suite::B", "e1", "automation")
        self.assertEqual(set(self.store.triage("portal")), {"Suite::A", "Suite::B"})
        # An older execution imported later must not clear the current triage.
        self.add({"A": "PASS", "B": "PASS"}, "2026-11-01T10:00:00", "e0")
        self.assertEqual(set(self.store.triage("portal")), {"Suite::A", "Suite::B"})
        self.add({"A": "PASS", "B": "FAIL"}, "2026-12-02T10:00:00", "e2")
        self.assertEqual(set(self.store.triage("portal")), {"Suite::B"})
        with self.assertRaises(ValueError):
            self.store.set_triage("portal", "Suite::B", "e2", "not-a-category")

    def test_quarantine_and_target(self):
        self.add({"A": "PASS", "B": "FAIL"}, "2026-12-01T10:00:00", "e1")
        with self.assertRaises(ValueError):
            self.store.set_quarantine("portal", "Suite::B", True)
        self.store.set_quarantine("portal", "Suite::B", True, reason="instável")
        self.store.set_automation_target("portal", 10)
        metadata, _, _ = self.store.load("portal")
        self.assertEqual(set(metadata["quarantine"]), {"Suite::B"})
        self.assertEqual(metadata["automation_target"], 10)
        self.store.set_quarantine("portal", "Suite::B", False)
        with self.assertRaises(ValueError):
            self.store.set_automation_target("portal", 0)
        self.assertEqual(self.store.load("portal")[0]["quarantine"], {})

    def test_migrates_version_2_database(self):
        legacy = Path(self.tmp.name) / "legacy.sqlite3"
        connection = sqlite3.connect(legacy)
        connection.executescript("""
            CREATE TABLE systems (id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE executions (
                id INTEGER PRIMARY KEY AUTOINCREMENT, system_id TEXT NOT NULL REFERENCES systems(id)
                ON DELETE CASCADE, execution_id TEXT NOT NULL, timestamp TEXT NOT NULL,
                system_version TEXT NOT NULL, total INTEGER NOT NULL, passed INTEGER NOT NULL,
                failed INTEGER NOT NULL, skipped INTEGER NOT NULL, elapsed_s REAL NOT NULL,
                pass_rate REAL NOT NULL, archive_relpath TEXT, results_relpath TEXT,
                imported_at TEXT NOT NULL, UNIQUE(system_id, execution_id));
            CREATE TABLE test_snapshots (
                execution_pk INTEGER NOT NULL REFERENCES executions(id) ON DELETE CASCADE,
                stable_id TEXT NOT NULL, suite_name TEXT NOT NULL, test_name TEXT NOT NULL,
                status TEXT NOT NULL, elapsed_s REAL NOT NULL, artifacts INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(execution_pk, stable_id));
            CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
            INSERT INTO systems VALUES('old', 'Old', '2026-01-01');
            INSERT INTO executions(system_id,execution_id,timestamp,system_version,total,passed,
                failed,skipped,elapsed_s,pass_rate,imported_at)
                VALUES('old','x','2026-01-01T10:00:00','1',1,1,0,0,1.0,100,'2026-01-01');
            INSERT INTO test_snapshots VALUES(1,'S::T','S','T','PASS',1.0,0);
            PRAGMA user_version = 2;
        """)
        connection.close()
        store = SQLiteStore(legacy)
        metadata, history, _ = store.load("old")
        self.assertEqual(history[0].tests[0]["status"], "PASS")
        self.assertEqual(history[0].metadata, {})
        self.assertIsNone(metadata["automation_target"])
        with sqlite3.connect(legacy) as check:
            self.assertEqual(check.execute("PRAGMA user_version").fetchone()[0], 3)


class TestQualityWeb(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.database = Path(self.tmp.name) / "history.sqlite3"
        self.app = create_app({"TESTING": True, "DATABASE": self.database})
        self.app.config["LOCAL_ORIGIN"] = ORIGIN
        self.app.config["INGEST_TOKEN"] = "automation-secret"
        self.client = self.app.test_client()
        self.addCleanup(self.app.extensions["jobs"].close)
        self.addCleanup(self.app.extensions["imports"].close)
        self.headers = {"X-Session-Token": self.app.config["SESSION_TOKEN"], "Origin": ORIGIN}
        store = SQLiteStore(self.database)
        for timestamp, execution_id, statuses in (
            ("2026-12-01T10:00:00", "e1", {"A": "PASS", "B": "PASS"}),
            ("2026-12-02T10:00:00", "e2", {"A": "FAIL", "B": "PASS", "C": "PASS"}),
        ):
            suites, stats = suites_for(statuses)
            store.add_execution("portal", "Portal", "1.0", timestamp, suites, stats, execution_id,
                                metadata={"build_id": execution_id})

    def post(self, path, data):
        return self.client.post(path, base_url=ORIGIN, headers=self.headers, json=data)

    def test_quality_admin_requires_session_token(self):
        response = self.client.post("/api/quality/triage", base_url=ORIGIN, json={})
        self.assertEqual(response.status_code, 403)
        response = self.client.post("/public/api/quality/triage", json={})
        self.assertIn(response.status_code, (404, 405))

    def test_triage_quarantine_and_target_flow(self):
        state = self.client.get("/api/quality?system_id=portal", base_url=ORIGIN, headers=self.headers)
        self.assertEqual(state.status_code, 200)
        self.assertEqual([t["test_name"] for t in state.json["failing"]], ["A"])
        response = self.post("/api/quality/triage", {
            "system_id": "portal", "stable_id": "Suite::A", "execution_id": "e2",
            "category": "environment", "owner": "Equipe QA", "ticket": "https://jira/BUG-1",
        })
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(self.post("/api/quality/triage", {
            "system_id": "portal", "stable_id": "Suite::A", "category": "nope"}).status_code, 400)
        self.assertEqual(self.post("/api/quality/quarantine", {
            "system_id": "portal", "stable_id": "Suite::A", "quarantined": True,
            "reason": "Ambiente instável"}).status_code, 200)
        self.assertEqual(self.post("/api/quality/target", {
            "system_id": "portal", "automation_target": 6}).status_code, 200)
        self.assertEqual(self.post("/api/quality/target", {
            "system_id": "portal", "automation_target": "6"}).status_code, 400)

        insights = self.client.get("/public/api/systems/portal/insights").json
        self.assertEqual(insights["failing"][0]["triage"]["category"], "environment")
        self.assertTrue(insights["failing"][0]["quarantined"])
        self.assertEqual(insights["insights"]["effective"]["pass_rate"], 100.0)
        self.assertEqual(insights["insights"]["coverage_pct"], 50.0)
        self.assertEqual(insights["latest"]["metadata"], {"build_id": "e2"})

        overview_data = self.client.get("/public/api/overview?period=all&granularity=month").json
        application = overview_data["applications"][0]
        self.assertEqual(application["effective"]["pass_rate"], 100.0)
        self.assertEqual(application["tests_added"], 1)
        self.assertEqual(overview_data["indicators"]["coverage"]["pct"], 50.0)
        self.assertEqual(self.client.get("/public/api/overview?granularity=year").status_code, 400)

    def test_executions_and_compare_endpoints(self):
        executions = self.client.get("/public/api/systems/portal/executions").json["executions"]
        self.assertEqual([item["execution_id"] for item in executions], ["e2", "e1"])
        result = self.client.get("/public/api/systems/portal/compare").json
        self.assertEqual(result["base"]["execution_id"], "e1")
        self.assertEqual(result["counts"]["new_failures"], 1)
        self.assertEqual(result["counts"]["added"], 1)
        result = self.client.get("/public/api/systems/portal/compare?base=e2&target=e1").json
        self.assertEqual(result["counts"]["fixed"], 1)
        self.assertEqual(self.client.get("/public/api/systems/portal/compare?base=e1&target=e1").status_code, 400)
        self.assertEqual(self.client.get("/public/api/systems/portal/compare?base=zzz").status_code, 404)
        # "e" is an ambiguous prefix; an exact id wins over longer ids sharing its prefix.
        self.assertEqual(self.client.get("/public/api/systems/portal/compare?base=e").status_code, 404)
        suites, stats = suites_for({"A": "PASS"})
        SQLiteStore(self.database).add_execution("portal", "Portal", "1.0", "2026-12-03T10:00:00",
                                                 suites, stats, "e10")
        result = self.client.get("/public/api/systems/portal/compare?base=e1&target=e10")
        self.assertEqual(result.status_code, 200, result.json)
        self.assertEqual(result.json["base"]["execution_id"], "e1")
        self.assertEqual(self.client.get("/public/api/systems/Bad!/insights").status_code, 400)
        self.assertEqual(self.client.get("/public/api/systems/missing/insights").status_code, 404)

    def test_report_shows_quality_panel_triage_and_traceability(self):
        SQLiteStore(self.database).set_triage("portal", "Suite::A", "e2", "product_bug", ticket="BUG-7")
        # The detailed report needs stored output.xml; render through the store directly.
        store = SQLiteStore(self.database)
        metadata, history, directory = store.load("portal")
        data = store.report_data(metadata, history, directory, "Relatório")
        self.assertEqual(data.triage["Suite::A"]["ticket"], "BUG-7")
        self.assertEqual(data.execution_metadata, {"build_id": "e2"})
        from core.report_renderer import ReportRenderer
        data.suites, _ = suites_for({"A": "FAIL", "B": "PASS", "C": "PASS"})
        html = ReportRenderer(Path(self.tmp.name)).render_html(data)
        self.assertIn("Qualidade da automação", html)
        self.assertIn("Defeito do produto", html)
        self.assertIn("BUG-7", html)
        self.assertIn("Build:", html)

    def test_automation_import_records_pipeline_metadata(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as bundle:
            bundle.writestr("output.xml", (ROOT / "example/output.xml").read_bytes())
        stream.seek(0)
        response = self.client.post(
            "/api/automation/imports", base_url="http://pipeline.example",
            headers={"Authorization": "Bearer automation-secret"},
            data={"file": (stream, "results.zip"), "system_id": "pipeline", "system_name": "Pipeline",
                  "system_version": "1", "branch": "refs/heads/main", "commit": "-abc",
                  "build_url": "https://dev.azure.com/x/_build/results?buildId=9",
                  "triggered_by": "Ana Souza"},
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 202, response.json)
        self.app.extensions["jobs"].worker.join(timeout=30)
        status = self.app.extensions["jobs"].status(response.json["import_id"])
        self.assertEqual(status["items"][0]["status"], "completed", status)
        latest = SQLiteStore(self.database).history("pipeline")[-1]
        self.assertEqual(latest.metadata["commit"], "-abc")
        self.assertEqual(latest.metadata["triggered_by"], "Ana Souza")

        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as bundle:
            bundle.writestr("output.xml", (ROOT / "example/output.xml").read_bytes())
        stream.seek(0)
        bad = self.client.post(
            "/api/automation/imports", base_url="http://pipeline.example",
            headers={"Authorization": "Bearer automation-secret"},
            data={"file": (stream, "results.zip"), "system_id": "pipeline", "system_name": "Pipeline",
                  "system_version": "1", "build_url": "file:///etc/passwd"},
            content_type="multipart/form-data",
        )
        self.assertEqual(bad.status_code, 400)

    def test_job_command_passes_metadata_as_single_arguments(self):
        item = JobManager._make_item({"path": "/tmp/x", "system_id": "a", "name": "A",
                                      "system_version": "1", "metadata": {"commit": "-x", "build_id": "7"}})
        command = JobManager._command_for(item, "/tmp/db")
        self.assertIn("--commit=-x", command)
        self.assertIn("--build-id=7", command)

    def test_admin_token_from_environment(self):
        with patch.dict("os.environ", {"ROBOT_REPORT_ADMIN_TOKEN": "x" * 30}):
            app = create_app({"TESTING": True, "DATABASE": self.database})
            self.addCleanup(app.extensions["jobs"].close)
            self.addCleanup(app.extensions["imports"].close)
            self.assertEqual(app.config["SESSION_TOKEN"], "x" * 30)
        with patch.dict("os.environ", {"ROBOT_REPORT_ADMIN_TOKEN": "short"}):
            with self.assertRaises(RuntimeError):
                create_app({"TESTING": True, "DATABASE": self.database})


class TestBackup(unittest.TestCase):
    def test_backup_copies_database_and_prunes_old_copies(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "backup_database", ROOT / "scripts" / "backup_database.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as tmp:
            database = Path(tmp) / "history.sqlite3"
            store = SQLiteStore(database)
            suites, stats = suites_for({"A": "PASS"})
            store.add_execution("portal", "Portal", "1", "2026-12-01T10:00:00", suites, stats, "e1")
            destination = Path(tmp) / "backups"
            copies = [module.backup_database(database, destination, keep=2) for _ in range(3)]
            remaining = sorted(destination.glob("*.sqlite3"))
            self.assertEqual(remaining, copies[1:])
            self.assertEqual(len(SQLiteStore(copies[-1]).history("portal")), 1)
            with self.assertRaises(ValueError):
                module.backup_database(database, destination, keep=0)


if __name__ == "__main__":
    unittest.main()
