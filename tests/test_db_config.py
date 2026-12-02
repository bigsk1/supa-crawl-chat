import importlib

import pytest


@pytest.fixture
def get_db_params(monkeypatch):
    for var in ("DATABASE_URL", "SUPABASE_URL", "SUPABASE_HOST", "SUPABASE_PORT", "SUPABASE_DB",
                "SUPABASE_KEY", "SUPABASE_PASSWORD", "DB_USER"):
        monkeypatch.delenv(var, raising=False)
    import dotenv
    import db_setup

    # Reloading db_setup re-runs load_dotenv(); keep a developer's real .env out of these tests.
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: False)

    return importlib.reload(db_setup).get_db_params


def test_database_url_wins_and_handles_special_characters(get_db_params, monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "postgresql://ignored:x@old:1/old")
    monkeypatch.setenv("DATABASE_URL", "postgresql://app:p%40ss%3Aw0rd@db.example:6543/crawl?sslmode=require")

    params = get_db_params()

    assert params["host"] == "db.example"
    assert params["port"] == 6543
    assert params["user"] == "app"
    assert params["password"] == "p@ss:w0rd"
    assert params["database"] == "crawl"
    assert params["sslmode"] == "require"


def test_supabase_pooler_style_url(get_db_params, monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "postgresql://postgres.abcd:secret@aws-0-us-east-2.pooler.supabase.com:5432/postgres")

    params = get_db_params()

    assert params["user"] == "postgres.abcd"
    assert params["host"] == "aws-0-us-east-2.pooler.supabase.com"


def test_legacy_host_port_url(get_db_params, monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "10.0.0.5:54322")
    monkeypatch.setenv("SUPABASE_PASSWORD", "pw")

    params = get_db_params()

    assert (params["host"], params["port"], params["password"]) == ("10.0.0.5", 54322, "pw")


def test_defaults_to_localhost_not_a_private_ip(get_db_params):
    params = get_db_params()

    assert params["host"] == "localhost"
    assert params["port"] == 5432
