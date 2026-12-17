"""SQLite persistence for systems, executions, test snapshots, and latest artifacts."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import shutil
import sqlite3
from typing import Iterator

import json

from core.history_manager import HistoryManager
from core.xml_parser import RobotOutputParser
from models import EXECUTION_METADATA_FIELDS, ExecutionStats, HistoryEntry, ReportData

FAILURE_CATEGORIES = {
    "product_bug": "Defeito do produto",
    "automation": "Problema na automação",
    "environment": "Ambiente / infraestrutura",
    "test_data": "Massa de dados",
    "under_analysis": "Em análise",
}
MAX_METADATA_LENGTH = 500
MAX_TRIAGE_TEXT = 2000


def default_database_path() -> Path:
    configured = os.environ.get("ROBOT_REPORT_DATABASE")
    if configured:
        return Path(configured).expanduser().resolve()
    return Path(__file__).resolve().parent.parent / "robot-results" / "report_history.sqlite3"


def _timestamp(value: str | datetime | None) -> str:
    if not value:
        value = "1970-01-01T00:00:00"
    normalized = HistoryManager._timestamp(value)
    try:
        parsed = datetime.fromisoformat(normalized.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"Data de execução inválida: {normalized}") from exc
    if parsed.tzinfo is None:
        return parsed.isoformat(timespec="seconds")
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")


class SQLiteStore:
    """Repository backed by a versioned, transactional SQLite database."""

    SCHEMA_VERSION = 3

    def __init__(self, database: Path | str | None = None) -> None:
        self.database = Path(database or default_database_path()).expanduser().resolve()
        self.artifacts_root = self.database.parent / "executions"
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self.artifacts_root.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.database, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
        try:
            yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version < 0 or version > self.SCHEMA_VERSION:
                raise RuntimeError(f"Versão de banco SQLite não suportada: {version}")
            if version == 0:
                connection.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE systems (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE executions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    system_id TEXT NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
                    execution_id TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    system_version TEXT NOT NULL,
                    total INTEGER NOT NULL,
                    passed INTEGER NOT NULL,
                    failed INTEGER NOT NULL,
                    skipped INTEGER NOT NULL,
                    elapsed_s REAL NOT NULL,
                    pass_rate REAL NOT NULL,
                    archive_relpath TEXT,
                    results_relpath TEXT,
                    imported_at TEXT NOT NULL,
                    UNIQUE(system_id, execution_id)
                );
                CREATE TABLE test_snapshots (
                    execution_pk INTEGER NOT NULL REFERENCES executions(id) ON DELETE CASCADE,
                    stable_id TEXT NOT NULL,
                    suite_name TEXT NOT NULL,
                    test_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    elapsed_s REAL NOT NULL,
                    artifacts INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(execution_pk, stable_id)
                );
                CREATE INDEX executions_by_system_date
                    ON executions(system_id, timestamp, execution_id);
                CREATE INDEX test_snapshots_by_test
                    ON test_snapshots(stable_id, execution_pk);
                PRAGMA user_version = 1;
                COMMIT;
            """)
            if version < 2:
                connection.executescript("""
                    BEGIN IMMEDIATE;
                    CREATE TABLE IF NOT EXISTS schema_migrations (
                        version INTEGER PRIMARY KEY,
                        applied_at TEXT NOT NULL
                    );
                    INSERT OR IGNORE INTO schema_migrations(version, applied_at)
                    VALUES(2, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'));
                    PRAGMA user_version = 2;
                    COMMIT;
                """)
            if version < 3:
                connection.executescript("""
                    BEGIN IMMEDIATE;
                    ALTER TABLE systems ADD COLUMN automation_target INTEGER;
                    ALTER TABLE executions ADD COLUMN branch TEXT NOT NULL DEFAULT '';
                    ALTER TABLE executions ADD COLUMN commit_sha TEXT NOT NULL DEFAULT '';
                    ALTER TABLE executions ADD COLUMN build_id TEXT NOT NULL DEFAULT '';
                    ALTER TABLE executions ADD COLUMN build_url TEXT NOT NULL DEFAULT '';
                    ALTER TABLE executions ADD COLUMN environment TEXT NOT NULL DEFAULT '';
                    ALTER TABLE executions ADD COLUMN triggered_by TEXT NOT NULL DEFAULT '';
                    ALTER TABLE test_snapshots ADD COLUMN message TEXT NOT NULL DEFAULT '';
                    ALTER TABLE test_snapshots ADD COLUMN tags TEXT NOT NULL DEFAULT '';
                    CREATE TABLE failure_triage (
                        system_id TEXT NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
                        stable_id TEXT NOT NULL,
                        execution_id TEXT NOT NULL,
                        category TEXT NOT NULL,
                        owner TEXT NOT NULL DEFAULT '',
                        ticket TEXT NOT NULL DEFAULT '',
                        comment TEXT NOT NULL DEFAULT '',
                        updated_at TEXT NOT NULL,
                        PRIMARY KEY(system_id, stable_id)
                    );
                    CREATE TABLE test_quarantine (
                        system_id TEXT NOT NULL REFERENCES systems(id) ON DELETE CASCADE,
                        stable_id TEXT NOT NULL,
                        reason TEXT NOT NULL DEFAULT '',
                        owner TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL,
                        PRIMARY KEY(system_id, stable_id)
                    );
                    INSERT OR IGNORE INTO schema_migrations(version, applied_at)
                    VALUES(3, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'));
                    PRAGMA user_version = 3;
                    COMMIT;
                """)

    def orphaned_artifact_directories(self) -> list[Path]:
        """List artifact bundles not referenced by any registered execution."""
        with self._connection() as connection:
            archive_rows = connection.execute(
                "SELECT archive_relpath FROM executions "
                "WHERE archive_relpath IS NOT NULL"
            )
            referenced = {
                str(self.database.parent / Path(row[0]).parent)
                for row in archive_rows
            }
            results_rows = connection.execute(
                "SELECT results_relpath FROM executions "
                "WHERE results_relpath IS NOT NULL"
            )
            referenced.update(
                str(self.database.parent / Path(row[0]).parent)
                for row in results_rows
            )
        candidates = []
        for system_directory in self.artifacts_root.iterdir():
            if not system_directory.is_dir() or system_directory.name.startswith(".pending-"):
                continue
            for bundle in system_directory.iterdir():
                if bundle.is_dir() and str(bundle.resolve()) not in referenced:
                    candidates.append(bundle)
        return sorted(candidates)

    def cleanup_orphaned_artifacts(self, delete: bool = False) -> list[str]:
        candidates = self.orphaned_artifact_directories()
        relative = [str(path.relative_to(self.database.parent)) for path in candidates]
        if delete:
            for path in candidates:
                shutil.rmtree(path)
        return relative

    @staticmethod
    def validate_system_id(system_id: str) -> None:
        valid_id = isinstance(system_id, str) and re.fullmatch(
            r"[a-z0-9]+(?:-[a-z0-9]+)*", system_id
        )
        if not valid_id:
            raise ValueError("Identificador do sistema: use letras minúsculas, números e hífens.")

    def systems(self) -> list[tuple[dict[str, object], list[HistoryEntry], Path]]:
        """Load every system with a fixed number of queries (no N+1)."""
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM systems ORDER BY name COLLATE NOCASE, id"
            ).fetchall()
            return self._load_rows(connection, rows)

    def load(
        self, system_id: str
    ) -> tuple[dict[str, object], list[HistoryEntry], Path]:
        self.validate_system_id(system_id)
        with self._connection() as connection:
            system = connection.execute("SELECT * FROM systems WHERE id=?", (system_id,)).fetchone()
            if system is None:
                raise ValueError(f"Sistema inexistente: {system_id}")
            return self._load_rows(connection, [system])[0]

    def _load_rows(
        self, connection: sqlite3.Connection, systems: list[sqlite3.Row]
    ) -> list[tuple[dict[str, object], list[HistoryEntry], Path]]:
        if not systems:
            return []
        ids = [row["id"] for row in systems]
        marks = ",".join("?" * len(ids))
        executions = connection.execute(
            f"SELECT * FROM executions WHERE system_id IN ({marks}) "
            "ORDER BY system_id, timestamp, execution_id",
            ids,
        ).fetchall()
        snapshots: dict[int, list[dict[str, object]]] = {}
        for test in connection.execute(
            "SELECT s.* FROM test_snapshots s JOIN executions e ON e.id = s.execution_pk "
            f"WHERE e.system_id IN ({marks}) ORDER BY s.execution_pk, s.stable_id",
            ids,
        ):
            snapshots.setdefault(test["execution_pk"], []).append(self._snapshot(test))
        by_system: dict[str, list[sqlite3.Row]] = {}
        for row in executions:
            by_system.setdefault(row["system_id"], []).append(row)
        quarantine = self._quarantine_rows(connection, ids)
        result = []
        for system in systems:
            rows = by_system.get(system["id"], [])
            entries = [self._entry(row, snapshots.get(row["id"], [])) for row in rows]
            current = next((row for row in reversed(rows) if row["results_relpath"]), None)
            current_id = current["execution_id"] if current else None
            directory = (
                self.artifacts_root / system["id"] / current_id
                if current_id
                else self.artifacts_root / system["id"]
            )
            metadata = {
                "schema_version": self.SCHEMA_VERSION,
                "id": system["id"],
                "name": system["name"],
                "current_execution_id": current_id,
                "automation_target": system["automation_target"],
                "quarantine": quarantine.get(system["id"], {}),
            }
            result.append((metadata, entries, directory))
        return result

    @staticmethod
    def _snapshot(test: sqlite3.Row) -> dict[str, object]:
        item: dict[str, object] = {
            "stable_id": test["stable_id"],
            "suite_name": test["suite_name"],
            "test_name": test["test_name"],
            "status": test["status"],
            "elapsed_s": test["elapsed_s"],
            "artifacts": test["artifacts"],
        }
        # Campos opcionais ficam fora do dicionário quando vazios, para não
        # inflar o JSON embutido no relatório HTML.
        if test["message"]:
            item["message"] = test["message"]
        if test["tags"]:
            try:
                item["tags"] = json.loads(test["tags"])
            except ValueError:
                pass
        return item

    @staticmethod
    def _entry(row: sqlite3.Row, tests: list[dict[str, object]]) -> HistoryEntry:
        metadata = {
            "branch": row["branch"],
            "commit": row["commit_sha"],
            "build_id": row["build_id"],
            "build_url": row["build_url"],
            "environment": row["environment"],
            "triggered_by": row["triggered_by"],
        }
        return HistoryEntry(
            timestamp=row["timestamp"],
            total=row["total"],
            passed=row["passed"],
            failed=row["failed"],
            skipped=row["skipped"],
            elapsed_s=row["elapsed_s"],
            pass_rate=row["pass_rate"],
            version=f"{row['timestamp'][:10]} · {row['execution_id'][:8]}",
            tests=tests,
            execution_id=row["execution_id"],
            system_version=row["system_version"],
            metadata={key: value for key, value in metadata.items() if value},
        )

    def history(self, system_id: str) -> list[HistoryEntry]:
        return self.load(system_id)[1]

    def import_history_entries(
        self, system_id: str, system_name: str, entries: list[HistoryEntry]
    ) -> int:
        """Insert precomputed execution summaries directly into SQLite."""
        self.validate_system_id(system_id)
        if not system_name.strip():
            raise ValueError("Informe o nome do sistema.")
        inserted = 0
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "INSERT INTO systems(id,name,created_at) VALUES(?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET name=excluded.name",
                (system_id, system_name.strip(), now),
            )
            for index, entry in enumerate(entries):
                timestamp = _timestamp(entry.timestamp)
                payload = repr((timestamp, entry.total, entry.passed, entry.failed,
                                entry.skipped, entry.elapsed_s, entry.tests, index))
                execution_id = entry.execution_id or "legacy-" + hashlib.sha256(
                    payload.encode("utf-8")
                ).hexdigest()
                cursor = connection.execute(
                    "INSERT OR IGNORE INTO executions(system_id,execution_id,timestamp,"
                    "system_version,total,passed,failed,skipped,elapsed_s,pass_rate,"
                    "archive_relpath,results_relpath,imported_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,NULL,NULL,?)",
                    (system_id, execution_id, timestamp, entry.system_version or "não informada",
                     entry.total, entry.passed, entry.failed, entry.skipped, entry.elapsed_s,
                     entry.pass_rate, now),
                )
                if cursor.rowcount == 0:
                    continue
                inserted += 1
                connection.executemany(
                    "INSERT OR IGNORE INTO test_snapshots(execution_pk,stable_id,suite_name,"
                    "test_name,status,elapsed_s,artifacts,message,tags) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    [self._snapshot_values(cursor.lastrowid, test) for test in entry.tests],
                )
            connection.commit()
        return inserted

    def add_execution(
        self,
        system_id: str,
        system_name: str,
        system_version: str,
        timestamp: str | datetime | None,
        suites: list,
        stats: ExecutionStats,
        execution_id: str,
        staged_bundle: Path | None = None,
        metadata: dict[str, str] | None = None,
    ) -> tuple[bool, list[HistoryEntry]]:
        self.validate_system_id(system_id)
        if not system_name.strip() or not system_version.strip():
            raise ValueError("Informe o nome do sistema e a versão do produto.")
        execution_metadata = self.clean_execution_metadata(metadata)
        normalized_timestamp = _timestamp(timestamp)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        final_directory = self.artifacts_root / system_id / execution_id
        moved = False
        old_directories: list[Path] = []
        try:
            with self._connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    "INSERT INTO systems(id,name,created_at) VALUES(?,?,?) "
                    "ON CONFLICT(id) DO UPDATE SET name=excluded.name",
                    (system_id, system_name.strip(), now),
                )
                duplicate = connection.execute(
                    "SELECT id FROM executions WHERE system_id=? AND execution_id=?",
                    (system_id, execution_id)).fetchone()
                if duplicate:
                    connection.commit()
                    return False, self.history(system_id)
                previous = connection.execute(
                    "SELECT id,execution_id,timestamp,results_relpath "
                    "FROM executions WHERE system_id=? AND results_relpath IS NOT NULL "
                    "ORDER BY timestamp DESC, execution_id DESC LIMIT 1",
                    (system_id,),
                ).fetchone()
                current_key = (
                    (previous["timestamp"], previous["execution_id"])
                    if previous
                    else None
                )
                incoming_key = (normalized_timestamp, execution_id)
                is_current = current_key is None or incoming_key > current_key
                archive_relpath = results_relpath = None
                if is_current and staged_bundle is not None:
                    final_directory.parent.mkdir(parents=True, exist_ok=True)
                    # The database may have been reset while its artifact volume
                    # was preserved. In that case this path is an orphan from an
                    # earlier import and os.replace() cannot replace a non-empty
                    # directory. A matching database row was checked above, so
                    # no registered execution points to this bundle.
                    if final_directory.exists():
                        shutil.rmtree(final_directory)
                    os.replace(staged_bundle, final_directory)
                    moved = True
                    relative_directory = final_directory.relative_to(self.database.parent)
                    archive_relpath = str(relative_directory / "original.zip")
                    results_relpath = str(relative_directory / "results")
                cursor = connection.execute(
                    "INSERT INTO executions("
                    "system_id,execution_id,timestamp,system_version,total,passed,failed,skipped,"
                    "elapsed_s,pass_rate,archive_relpath,results_relpath,imported_at,"
                    "branch,commit_sha,build_id,build_url,environment,triggered_by) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        system_id,
                        execution_id,
                        normalized_timestamp,
                        system_version.strip(),
                        stats.total,
                        stats.passed,
                        stats.failed,
                        stats.skipped,
                        round(stats.elapsed_s, 2),
                        stats.pass_rate,
                        archive_relpath,
                        results_relpath,
                        now,
                        *(execution_metadata.get(key, "") for key in EXECUTION_METADATA_FIELDS),
                    ),
                )
                snapshots = HistoryManager._test_snapshots(suites)
                connection.executemany(
                    "INSERT INTO test_snapshots("
                    "execution_pk,stable_id,suite_name,test_name,status,elapsed_s,artifacts,"
                    "message,tags) VALUES(?,?,?,?,?,?,?,?,?)",
                    [self._snapshot_values(cursor.lastrowid, test) for test in snapshots],
                )
                latest_key = connection.execute(
                    "SELECT timestamp, execution_id FROM executions WHERE system_id=? "
                    "ORDER BY timestamp DESC, execution_id DESC LIMIT 1",
                    (system_id,),
                ).fetchone()
                if tuple(latest_key) == incoming_key:
                    # A triagem descreve a falha atual; quando o teste volta a
                    # passar na execução mais recente, ela deixa de valer.
                    connection.executemany(
                        "DELETE FROM failure_triage WHERE system_id=? AND stable_id=?",
                        [(system_id, str(test["stable_id"])) for test in snapshots
                         if test["status"] == "PASS"],
                    )
                if is_current and previous:
                    old_relpaths = {previous["results_relpath"]}
                    old = connection.execute(
                        "SELECT archive_relpath FROM executions WHERE id=?",
                        (previous["id"],),
                    ).fetchone()
                    if old and old["archive_relpath"]:
                        old_relpaths.add(old["archive_relpath"])
                    old_directories = [
                        self.database.parent / Path(rel).parent
                        for rel in old_relpaths
                        if rel
                    ]
                    connection.execute(
                        "UPDATE executions SET archive_relpath=NULL,results_relpath=NULL "
                        "WHERE id=?",
                        (previous["id"],),
                    )
                connection.commit()
                moved = False
            for directory in set(old_directories):
                if directory.exists():
                    shutil.rmtree(directory, ignore_errors=True)
            return True, self.history(system_id)
        except Exception:
            if moved and final_directory.exists():
                shutil.rmtree(final_directory, ignore_errors=True)
            raise

    @staticmethod
    def _snapshot_values(execution_pk: int, test: dict[str, object]) -> tuple:
        tags = test.get("tags") or []
        return (
            execution_pk,
            str(test.get("stable_id", "")),
            str(test.get("suite_name", "")),
            str(test.get("test_name", "")),
            str(test.get("status", "")),
            float(test.get("elapsed_s", 0) or 0),
            int(test.get("artifacts", 0) or 0),
            str(test.get("message", "") or ""),
            json.dumps(sorted(str(tag) for tag in tags), ensure_ascii=False) if tags else "",
        )

    @staticmethod
    def clean_execution_metadata(metadata: dict[str, object] | None) -> dict[str, str]:
        """Validate optional traceability fields sent by pipelines or the CLI."""
        cleaned: dict[str, str] = {}
        for key, value in (metadata or {}).items():
            if key not in EXECUTION_METADATA_FIELDS:
                raise ValueError(f"Metadado de execução desconhecido: {key}")
            if value is None:
                continue
            text = str(value).strip()
            if not text:
                continue
            if len(text) > MAX_METADATA_LENGTH:
                raise ValueError(f"O metadado {key} excede {MAX_METADATA_LENGTH} caracteres.")
            if key == "build_url" and not re.match(r"^https?://", text, re.IGNORECASE):
                raise ValueError("build_url deve começar com http:// ou https://.")
            cleaned[key] = text
        return cleaned

    # ---- Gestão da qualidade: meta, triagem e quarentena -----------------
    def _require_system(self, connection: sqlite3.Connection, system_id: str) -> None:
        self.validate_system_id(system_id)
        if connection.execute("SELECT 1 FROM systems WHERE id=?", (system_id,)).fetchone() is None:
            raise ValueError(f"Sistema inexistente: {system_id}")

    @staticmethod
    def _bounded_text(value: object, label: str, limit: int = MAX_TRIAGE_TEXT) -> str:
        text = "" if value is None else str(value).strip()
        if len(text) > limit:
            raise ValueError(f"{label} excede {limit} caracteres.")
        return text

    def set_automation_target(self, system_id: str, target: int | None) -> None:
        """Planned number of automated scenarios for the coverage indicator."""
        if target is not None:
            if isinstance(target, bool) or not isinstance(target, int) or target <= 0:
                raise ValueError("A meta de automação deve ser um inteiro positivo.")
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._require_system(connection, system_id)
            connection.execute(
                "UPDATE systems SET automation_target=? WHERE id=?", (target, system_id)
            )
            connection.commit()

    def set_triage(
        self,
        system_id: str,
        stable_id: str,
        execution_id: str,
        category: str,
        owner: str = "",
        ticket: str = "",
        comment: str = "",
    ) -> dict[str, object]:
        if category not in FAILURE_CATEGORIES:
            raise ValueError("Categoria de falha inválida.")
        stable_id = self._bounded_text(stable_id, "Identificador do teste", 1000)
        if not stable_id:
            raise ValueError("Informe o teste a ser triado.")
        execution_id = self._bounded_text(execution_id, "Execução", 200)
        values = {
            "owner": self._bounded_text(owner, "Responsável", 200),
            "ticket": self._bounded_text(ticket, "Ticket", 500),
            "comment": self._bounded_text(comment, "Comentário"),
        }
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._require_system(connection, system_id)
            connection.execute(
                "INSERT INTO failure_triage(system_id,stable_id,execution_id,category,owner,"
                "ticket,comment,updated_at) VALUES(?,?,?,?,?,?,?,?) "
                "ON CONFLICT(system_id,stable_id) DO UPDATE SET execution_id=excluded.execution_id,"
                "category=excluded.category,owner=excluded.owner,ticket=excluded.ticket,"
                "comment=excluded.comment,updated_at=excluded.updated_at",
                (system_id, stable_id, execution_id, category, values["owner"],
                 values["ticket"], values["comment"], now),
            )
            connection.commit()
        return {"stable_id": stable_id, "execution_id": execution_id, "category": category,
                "category_label": FAILURE_CATEGORIES[category], **values, "updated_at": now}

    def remove_triage(self, system_id: str, stable_id: str) -> None:
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._require_system(connection, system_id)
            connection.execute(
                "DELETE FROM failure_triage WHERE system_id=? AND stable_id=?",
                (system_id, str(stable_id)),
            )
            connection.commit()

    def triage(self, system_id: str) -> dict[str, dict[str, object]]:
        self.validate_system_id(system_id)
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM failure_triage WHERE system_id=?", (system_id,)
            ).fetchall()
        return {
            row["stable_id"]: {
                "stable_id": row["stable_id"],
                "execution_id": row["execution_id"],
                "category": row["category"],
                "category_label": FAILURE_CATEGORIES.get(row["category"], row["category"]),
                "owner": row["owner"],
                "ticket": row["ticket"],
                "comment": row["comment"],
                "updated_at": row["updated_at"],
            }
            for row in rows
        }

    def set_quarantine(
        self,
        system_id: str,
        stable_id: str,
        quarantined: bool,
        reason: str = "",
        owner: str = "",
    ) -> None:
        stable_id = self._bounded_text(stable_id, "Identificador do teste", 1000)
        if not stable_id:
            raise ValueError("Informe o teste.")
        reason = self._bounded_text(reason, "Motivo")
        owner = self._bounded_text(owner, "Responsável", 200)
        if quarantined and not reason:
            raise ValueError("Informe o motivo da quarentena.")
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._require_system(connection, system_id)
            if quarantined:
                connection.execute(
                    "INSERT INTO test_quarantine(system_id,stable_id,reason,owner,created_at) "
                    "VALUES(?,?,?,?,?) ON CONFLICT(system_id,stable_id) DO UPDATE SET "
                    "reason=excluded.reason,owner=excluded.owner",
                    (system_id, stable_id, reason, owner, now),
                )
            else:
                connection.execute(
                    "DELETE FROM test_quarantine WHERE system_id=? AND stable_id=?",
                    (system_id, stable_id),
                )
            connection.commit()

    def report_fingerprint(self, system_id: str) -> str:
        """Hash of everything shown in a system's report, without loading it.

        Changes when an execution is added or removed, or when triage,
        quarantine, target or name change.
        """
        self.validate_system_id(system_id)
        with self._connection() as connection:
            parts = [
                connection.execute(
                    "SELECT name, automation_target FROM systems WHERE id=?", (system_id,)
                ).fetchone(),
                connection.execute(
                    "SELECT COUNT(*), MAX(id), MAX(imported_at), "
                    "GROUP_CONCAT(results_relpath) FROM executions WHERE system_id=?",
                    (system_id,),
                ).fetchone(),
                connection.execute(
                    "SELECT stable_id, category, owner, ticket, comment, updated_at "
                    "FROM failure_triage WHERE system_id=? ORDER BY stable_id",
                    (system_id,),
                ).fetchall(),
                connection.execute(
                    "SELECT stable_id, reason, owner FROM test_quarantine "
                    "WHERE system_id=? ORDER BY stable_id",
                    (system_id,),
                ).fetchall(),
            ]
        if parts[0] is None:
            raise ValueError(f"Sistema inexistente: {system_id}")
        payload = repr([tuple(part) if isinstance(part, sqlite3.Row) else
                        [tuple(row) for row in part] for part in parts])
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @staticmethod
    def _quarantine_rows(
        connection: sqlite3.Connection, system_ids: list[str]
    ) -> dict[str, dict[str, dict[str, object]]]:
        marks = ",".join("?" * len(system_ids))
        result: dict[str, dict[str, dict[str, object]]] = {}
        for row in connection.execute(
            f"SELECT * FROM test_quarantine WHERE system_id IN ({marks})", system_ids
        ):
            result.setdefault(row["system_id"], {})[row["stable_id"]] = {
                "stable_id": row["stable_id"],
                "reason": row["reason"],
                "owner": row["owner"],
                "created_at": row["created_at"],
            }
        return result

    def remove_execution(self, system_id: str, execution_id: str) -> None:
        self.validate_system_id(system_id)
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT archive_relpath,results_relpath FROM executions "
                "WHERE system_id=? AND execution_id=?",
                (system_id, execution_id),
            ).fetchone()
            if row is None:
                raise ValueError(f"Execução inexistente em {system_id}: {execution_id}")
            paths = [row[key] for key in ("archive_relpath", "results_relpath") if row[key]]
            connection.execute(
                "DELETE FROM executions WHERE system_id=? AND execution_id=?",
                (system_id, execution_id),
            )
            connection.commit()
        if paths:
            shutil.rmtree(self.artifacts_root / system_id / execution_id, ignore_errors=True)

    def report_data(
        self,
        metadata: dict[str, object],
        history: list[HistoryEntry],
        directory: Path,
        title: str,
        issue_url: str = "",
    ) -> ReportData:
        latest = history[-1] if history else None
        stats = (
            ExecutionStats(
                **{
                    key: getattr(latest, key)
                    for key in (
                        "total",
                        "passed",
                        "failed",
                        "skipped",
                        "elapsed_s",
                    )
                }
            )
            if latest
            else ExecutionStats()
        )
        suites, errors, environment = [], [], {}
        current_id = metadata["current_execution_id"]
        if current_id:
            xml = directory / "results" / "output.xml"
            xml_hash = hashlib.sha256(xml.read_bytes()).hexdigest() if xml.is_file() else ""
            if xml_hash != current_id:
                raise ValueError(
                    f"Outputs de {metadata['id']} ausentes ou alterados; "
                    "reimporte a execução."
                )
            parser = RobotOutputParser(str(xml))
            suites, _ = parser.parse()
            errors, environment = parser.errors, parser.environment
        from core.quality_insights import system_insights

        triage = self.triage(str(metadata["id"]))
        quarantine = dict(metadata.get("quarantine") or {})
        return ReportData(
            stats=stats,
            suites=suites,
            history=history,
            title=f"{title} — {metadata['name']}",
            generated_at=datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
            version=latest.version if latest else "sem execuções",
            system_version=latest.system_version if latest else "",
            errors=errors,
            environment=environment,
            flaky_tests=HistoryManager.detect_flaky_tests(history),
            delta_stats=HistoryManager.compute_delta_stats(stats, history),
            failure_classifications=HistoryManager.classify_failures(history),
            issue_url_pattern=issue_url,
            detailed_execution_id=current_id or "",
            execution_metadata=dict(latest.metadata) if latest else {},
            triage=triage,
            quarantine=quarantine,
            insights=system_insights(metadata, history, triage=triage),
        )
