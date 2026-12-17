"""Importação guiada pelo Metadata da suíte raiz do Robot Framework."""
import io
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from core.import_service import ImportService
from core.sqlite_store import SQLiteStore
from core.web_app import create_app
from core.xml_parser import RobotOutputParser

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "http://127.0.0.1:5000"

SUITE = """*** Test Cases ***
Passa
    Log    ok
"""


def robot_output(directory: Path, *metadata: str, init: str | None = None) -> Path:
    """Run a tiny Robot suite and return its output.xml (real Robot output)."""
    tests = directory / "Tests"
    tests.mkdir(parents=True)
    (tests / "login.robot").write_text(SUITE, encoding="utf-8")
    if init is not None:
        (tests / "__init__.robot").write_text(init, encoding="utf-8")
    output = directory / "output.xml"
    command = [sys.executable, "-m", "robot", "--output", str(output), "--log", "NONE",
               "--report", "NONE", "--console", "none"]
    for item in metadata:
        command += ["--metadata", item]
    subprocess.run([*command, str(tests)], check=True, capture_output=True)
    return output


def zipped(output: Path) -> io.BytesIO:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as bundle:
        bundle.writestr("output.xml", output.read_bytes())
    stream.seek(0)
    return stream


class TestParserMetadata(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_reads_system_version_and_traceability(self):
        output = robot_output(
            self.root, "System:Portal do Cliente", "Versão do produto:2.4.1",
            "Ambiente:homologação", "Branch:main", "Build:123", "Triggered By:Pipeline",
        )
        parser = RobotOutputParser(str(output))
        parser.parse()
        self.assertTrue(parser.system_metadata_explicit)
        self.assertEqual(parser.system_metadata,
                         {"system_name": "Portal do Cliente", "system_id": "portal-do-cliente"})
        self.assertEqual(parser.product_version, "2.4.1")
        self.assertEqual(parser.execution_metadata, {
            "environment": "homologação", "branch": "main", "build_id": "123",
            "triggered_by": "Pipeline",
        })

    def test_init_file_metadata_and_placeholders(self):
        init = ("*** Settings ***\nMetadata    System    Portal\nMetadata    System Id    portal-cli\n"
                "Metadata    Version    ${VERSION}\nMetadata    Environment    ${AMBIENTE}\n\n"
                "*** Variables ***\n${VERSION}    não informada\n")
        # ${AMBIENTE} não existe: o Robot mantém o texto literal, que deve ser ignorado.
        parser = RobotOutputParser(str(robot_output(self.root, init=init)))
        parser.parse()
        self.assertEqual(parser.system_metadata["system_id"], "portal-cli")
        self.assertEqual(parser.product_version, "")
        self.assertEqual(parser.execution_metadata, {})

    def test_without_metadata_falls_back_to_suite_name(self):
        parser = RobotOutputParser(str(robot_output(self.root)))
        parser.parse()
        self.assertFalse(parser.system_metadata_explicit)
        self.assertEqual(parser.system_metadata["system_id"], "tests")


class TestImportServiceMetadata(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.service = ImportService(self.root / "db.sqlite3")
        self.addCleanup(self.service.close)

    def test_preview_exposes_metadata_and_drops_invalid_values(self):
        output = robot_output(self.root / "run", "System:Portal", "Version:3.0",
                              "Build URL:file:///etc/passwd", "Commit:abc123")
        result = self.service.prepare_upload(zipped(output))
        self.assertTrue(result["system_from_metadata"])
        self.assertEqual(result["system_version"], "3.0")
        self.assertEqual(result["execution_metadata"], {"commit": "abc123"})
        self.assertTrue(any("build_url" in item for item in result["errors"]))

    def test_import_source_uses_xml_version_and_explicit_values_win(self):
        output = robot_output(self.root / "run", "Version:3.0", "Branch:main", "Environment:hml")
        imported = self.service.import_source(
            output.parent, "portal", "Portal", "não informada", metadata={"branch": "release"},
        )
        entry = SQLiteStore(self.root / "db.sqlite3").history("portal")[-1]
        self.assertEqual(imported["system_version"], "3.0")
        self.assertEqual(entry.system_version, "3.0")
        self.assertEqual(entry.metadata["branch"], "release")
        self.assertEqual(entry.metadata["environment"], "hml")


class TestMetadataEntryPoints(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.database = self.root / "history.sqlite3"

    def test_cli_uses_metadata_when_options_are_omitted(self):
        output = robot_output(self.root / "run", "System:Portal do Cliente", "Version:2.4.1",
                              "Environment:hml")
        result = subprocess.run(
            [sys.executable, str(ROOT / "main.py"), "--results-dir", str(output.parent),
             "--database", str(self.database), "--no-report"],
            capture_output=True, text=True, cwd=str(ROOT),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        entry = SQLiteStore(self.database).history("portal-do-cliente")[-1]
        self.assertEqual(entry.system_version, "2.4.1")
        self.assertEqual(entry.metadata["environment"], "hml")

    def test_automation_api_accepts_only_the_zip(self):
        app = create_app({"TESTING": True, "DATABASE": self.database})
        app.config["INGEST_TOKEN"] = "automation-secret"
        self.addCleanup(app.extensions["jobs"].close)
        self.addCleanup(app.extensions["imports"].close)
        client = app.test_client()
        headers = {"Authorization": "Bearer automation-secret"}

        bare = robot_output(self.root / "bare")
        response = client.post("/api/automation/imports", base_url="http://pipeline.example",
                               headers=headers, data={"file": (zipped(bare), "r.zip")},
                               content_type="multipart/form-data")
        self.assertEqual(response.status_code, 400)
        self.assertIn("Metadata", response.json["error"])
        self.assertEqual(app.extensions["imports"].pending, {})

        output = robot_output(self.root / "meta", "System:Portal", "Version:5.1", "Branch:main")
        response = client.post("/api/automation/imports", base_url="http://pipeline.example",
                               headers=headers, data={"file": (zipped(output), "r.zip")},
                               content_type="multipart/form-data")
        self.assertEqual(response.status_code, 202, response.json)
        app.extensions["jobs"].worker.join(timeout=30)
        status = app.extensions["jobs"].status(response.json["import_id"])
        self.assertEqual(status["items"][0]["status"], "completed", status)
        entry = SQLiteStore(self.database).history("portal")[-1]
        self.assertEqual(entry.system_version, "5.1")
        self.assertEqual(entry.metadata["branch"], "main")


if __name__ == "__main__":
    unittest.main()
