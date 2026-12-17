"""Consistent online backup of the SQLite history database.

Uses SQLite's backup API, so it is safe while the web server is running (WAL
mode). Keeps the most recent ``--keep`` copies and deletes older ones.

    python scripts/backup_database.py --destination /backups --keep 14
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.sqlite_store import default_database_path  # noqa: E402

BACKUP_PREFIX = "report_history-"


def backup_database(database: Path, destination: Path, keep: int = 14) -> Path:
    """Copy ``database`` into ``destination`` and prune older copies."""
    if keep < 1:
        raise ValueError("--keep deve ser pelo menos 1.")
    if not database.is_file():
        raise FileNotFoundError(f"Banco não encontrado: {database}")
    destination.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    target = destination / f"{BACKUP_PREFIX}{stamp}.sqlite3"
    temporary = target.with_suffix(".partial")
    source = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    try:
        copy = sqlite3.connect(temporary)
        try:
            source.backup(copy)
            result = copy.execute("PRAGMA integrity_check").fetchone()[0]
            if result != "ok":
                raise RuntimeError(f"Cópia inconsistente: {result}")
        finally:
            copy.close()
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    finally:
        source.close()
    temporary.replace(target)
    backups = sorted(destination.glob(f"{BACKUP_PREFIX}*.sqlite3"))
    for old in backups[:-keep]:
        old.unlink()
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--database", type=Path, default=default_database_path())
    parser.add_argument("--destination", type=Path, required=True,
                        help="Pasta onde as cópias serão gravadas")
    parser.add_argument("--keep", type=int, default=14, help="Quantidade de cópias mantidas")
    args = parser.parse_args()
    try:
        target = backup_database(args.database.expanduser().resolve(),
                                 args.destination.expanduser().resolve(), args.keep)
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        print(f"Falha no backup: {exc}", file=sys.stderr)
        return 1
    print(f"Backup gravado em {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
