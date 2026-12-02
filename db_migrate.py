"""Versioned SQL migrations.

Files in ``migrations/`` named ``NNNN_description.sql`` are applied in order, once each,
and recorded in ``schema_migrations``. A Postgres advisory lock makes concurrent starts
(API + CLI, several workers) safe. ``{{EMBEDDING_DIM}}`` in a file is replaced with
``EMBEDDING_DIMENSIONS`` (default 1536) so fresh databases match the embedding model.

    python db_migrate.py            # apply pending migrations
    python db_migrate.py --status   # list applied / pending
"""

from __future__ import annotations

import argparse
import logging
import os
import threading
from pathlib import Path
from typing import Dict, List, Optional

import psycopg2

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
_LOCK_KEY = 0x5C_C4A7  # arbitrary constant shared by every app instance
_applied_once = False
_applied_lock = threading.Lock()

logger = logging.getLogger(__name__)


def embedding_dim() -> int:
    return int(os.getenv("EMBEDDING_DIMENSIONS", "1536"))


def _migration_files() -> List[Path]:
    return sorted(p for p in MIGRATIONS_DIR.glob("*.sql") if p.name[:4].isdigit())


def _render(sql: str) -> str:
    return sql.replace("{{EMBEDDING_DIM}}", str(embedding_dim()))


def _connect(params: Optional[Dict] = None):
    if params is None:
        from db_setup import db_params as params  # late import: reads env at call time
    return psycopg2.connect(**params)


def migration_status(params: Optional[Dict] = None) -> Dict[str, List[str]]:
    conn = _connect(params)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass('schema_migrations')")
            exists = cur.fetchone()[0] is not None
            applied = set()
            if exists:
                cur.execute("SELECT version FROM schema_migrations")
                applied = {r[0] for r in cur.fetchall()}
        names = [p.stem for p in _migration_files()]
        return {
            "applied": [n for n in names if n in applied],
            "pending": [n for n in names if n not in applied],
        }
    finally:
        conn.close()


def run_migrations(params: Optional[Dict] = None) -> List[str]:
    """Apply pending migrations. Returns the versions applied by this call."""
    conn = _connect(params)
    applied_now: List[str] = []
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_lock(%s)", (_LOCK_KEY,))
            try:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS schema_migrations (
                        version TEXT PRIMARY KEY,
                        applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
                    )
                    """
                )
                conn.commit()
                cur.execute("SELECT version FROM schema_migrations")
                done = {r[0] for r in cur.fetchall()}
                for path in _migration_files():
                    version = path.stem
                    if version in done:
                        continue
                    logger.info("Applying migration %s", version)
                    try:
                        cur.execute(_render(path.read_text()))
                        cur.execute(
                            "INSERT INTO schema_migrations (version) VALUES (%s)", (version,)
                        )
                        conn.commit()
                    except Exception:
                        conn.rollback()
                        logger.exception("Migration %s failed; rolled back", version)
                        raise
                    applied_now.append(version)
            finally:
                cur.execute("SELECT pg_advisory_unlock(%s)", (_LOCK_KEY,))
                conn.commit()
    finally:
        conn.close()
    return applied_now


def ensure_migrated(params: Optional[Dict] = None) -> None:
    """Run migrations once per process (cheap no-op afterwards)."""
    global _applied_once
    if _applied_once:
        return
    with _applied_lock:
        if not _applied_once:
            run_migrations(params)
            _applied_once = True


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--status", action="store_true", help="show applied and pending migrations")
    args = parser.parse_args()
    if args.status:
        st = migration_status()
        for v in st["applied"]:
            print(f"  applied  {v}")
        for v in st["pending"]:
            print(f"  pending  {v}")
    else:
        done = run_migrations()
        print("Applied: " + (", ".join(done) if done else "nothing (up to date)"))
