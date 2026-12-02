"""Migrations + search against a real Postgres with pgvector.

Skipped unless TEST_DATABASE_URL points at a disposable database, e.g.
    docker compose --profile pgvector up -d db
    TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5433/scc_test pytest tests/test_migrations_pg.py
The database is wiped (public schema dropped) at the start of the test.
"""

import os
import random

import pytest

psycopg2 = pytest.importorskip("psycopg2")

TEST_URL = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_URL, reason="TEST_DATABASE_URL not set")


@pytest.fixture
def params():
    from db_setup import _params_from_dsn

    p = _params_from_dsn(TEST_URL)
    conn = psycopg2.connect(**p)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
    conn.close()
    return p


def _vec(seed: int, dim: int = 1536):
    rnd = random.Random(seed)
    return [rnd.uniform(-1, 1) for _ in range(dim)]


def test_migrations_are_idempotent_and_search_works(params, monkeypatch):
    import db_migrate
    from db_client import SupabaseClient

    assert db_migrate.run_migrations(params) == ["0001_baseline", "0002_search_v2"]
    assert db_migrate.run_migrations(params) == []

    client = SupabaseClient(**{k: params[k] for k in ("host", "port", "database", "user", "password")})
    site_id = client.add_site("Docs", "https://docs.example")
    target = _vec(1)
    pages = [
        {"url": "https://docs.example/hnsw", "title": "HNSW indexes", "content": "pgvector hnsw index tuning ef_search",
         "embedding": target},
        {"url": "https://docs.example/other", "title": "Unrelated", "content": "gardening tips", "embedding": _vec(2)},
    ]
    client.add_pages(site_id, pages)

    vector_hits = client.search_by_embedding(target, threshold=0.5, limit=5, site_id=site_id)
    assert vector_hits and vector_hits[0]["url"] == "https://docs.example/hnsw"

    text_hits = client.search_by_text("hnsw index", limit=5, site_id=site_id)
    assert any(h["url"] == "https://docs.example/hnsw" for h in text_hits)

    fused = client.hybrid_search("hnsw index", target, threshold=0.5, limit=5, site_id=site_id)
    assert fused[0]["url"] == "https://docs.example/hnsw"
    assert fused[0]["vector_rank"] == 1

    conn = psycopg2.connect(**params)
    with conn.cursor() as cur:
        cur.execute("SELECT indexname FROM pg_indexes WHERE tablename = 'crawl_pages'")
        names = {r[0] for r in cur.fetchall()}
    conn.close()
    assert "crawl_pages_embedding_hnsw" in names
    assert "idx_crawl_pages_search_tsv" in names
    assert "crawl_pages_embedding_idx" not in names  # old ivfflat dropped
