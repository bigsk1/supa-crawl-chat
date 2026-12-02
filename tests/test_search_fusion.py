from db_client import SupabaseClient


def _hit(id_, url, **extra):
    return {"id": id_, "url": url, "title": f"t{id_}", **extra}


def _client(monkeypatch, vector, text):
    client = SupabaseClient()
    monkeypatch.setattr(client, "search_by_embedding", lambda *a, **k: [dict(h) for h in vector])
    monkeypatch.setattr(client, "search_by_text", lambda *a, **k: [dict(h) for h in text])
    return client


def test_documents_in_both_lists_rank_first(monkeypatch):
    vector = [_hit(1, "u1", similarity=0.9), _hit(2, "u2", similarity=0.8), _hit(3, "u3", similarity=0.7)]
    text = [_hit(3, "u3", rank=0.5), _hit(4, "u4", rank=0.4)]
    client = _client(monkeypatch, vector, text)

    results = client.hybrid_search("q", [0.0], threshold=0.3, limit=10)

    assert results[0]["id"] == 3  # rank 3 in vector + rank 1 in text beats rank 1 vector alone
    assert {r["id"] for r in results} == {1, 2, 3, 4}
    top = results[0]
    assert top["vector_rank"] == 3 and top["text_rank"] == 1
    assert top["similarity"] == 0.7  # keeps the real vector similarity


def test_keyword_only_hits_get_display_floor(monkeypatch):
    client = _client(monkeypatch, [], [_hit(9, "u9", rank=0.2)])

    results = client.hybrid_search("q", [0.0], limit=5)

    assert results == [results[0]]
    assert results[0]["similarity"] == 0.65
    assert results[0]["vector_score"] == 0.0


def test_limit_and_failure_isolation(monkeypatch):
    client = SupabaseClient()

    def boom(*a, **k):
        raise RuntimeError("vector index down")

    monkeypatch.setattr(client, "search_by_embedding", boom)
    monkeypatch.setattr(client, "search_by_text", lambda *a, **k: [_hit(i, f"u{i}", rank=1 / i) for i in range(1, 9)])

    results = client.hybrid_search("q", [0.0], limit=3)

    assert [r["id"] for r in results] == [1, 2, 3]
