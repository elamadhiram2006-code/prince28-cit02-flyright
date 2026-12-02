"""Tests for vector search API and query embedding cache."""

import pytest

from flyright.api.deps import get_retriever
from flyright.config import Settings
from flyright.ingest.embed import EmbeddingError, FakeEmbedder
from flyright.retrieval.retriever import MAX_REMEMBERED, Retriever
from tests.unit.helpers import hit


def test_search_returns_public_results(client, retriever):
    response = client.get(
        "/v1/search",
        params={"q": "passenger rights"},
    )

    assert response.status_code == 200
    body = response.json()

    assert body["query"] == "passenger rights"
    assert body["count"] == 2
    assert body["filters"] == {}

    first = body["results"][0]
    assert first["chunk_id"] == 1
    assert first["document"] == "Guide 1"
    assert first["page"] == 1
    assert first["headings"] == ["Guide", "Part 1"]
    assert first["kind"] == "text"
    assert first["score"] == 0.8
    assert "snippet" in first
    assert "text" not in first


def test_search_passes_metadata_filters(client, retriever):
    response = client.get(
        "/v1/search",
        params={
            "q": "passenger rights",
            "k": 3,
            "country": "India",
            "year": "2024",
        },
    )

    assert response.status_code == 200
    assert retriever.seen == {
        "query": "passenger rights",
        "k": 3,
        "filters": {"country": "India", "year": "2024"},
    }

    invalid = client.get(
        "/v1/search",
        params={"q": "passenger rights", "bad-key": "value"},
    )
    assert invalid.status_code == 400


def test_search_validates_query_and_limit(client):
    assert client.get("/v1/search").status_code == 422

    assert (
        client.get(
            "/v1/search",
            params={"q": "x"},
        ).status_code
        == 422
    )

    assert (
        client.get(
            "/v1/search",
            params={"q": "passenger rights", "k": 21},
        ).status_code
        == 422
    )


def test_search_without_embedding_key_returns_503_and_health_works(client):
    client.app.dependency_overrides.pop(get_retriever, None)
    client.app.state.embedder = None

    response = client.get(
        "/v1/search",
        params={"q": "passenger rights"},
    )

    assert response.status_code == 503
    assert "GEMINI_API_KEY" in response.json()["detail"]

    health = client.get("/health")
    assert health.status_code == 200


def test_embedding_error_returns_503(client, retriever):
    retriever.error = EmbeddingError("embedding service unavailable")

    response = client.get(
        "/v1/search",
        params={"q": "passenger rights"},
    )

    assert response.status_code == 503
    assert "embedding service unavailable" in response.json()["detail"]


@pytest.mark.asyncio
async def test_query_embedding_cache_and_memory_limit():
    settings = Settings(
        app_env="ci",
        database_url="postgresql://localhost:5432/unused",
        _env_file=None,
    )
    embedder = FakeEmbedder()
    memory = {}

    retriever = Retriever(None, embedder, settings, memory)

    first = await retriever.embed_query("Passenger Rights")
    second = await retriever.embed_query("  passenger   rights  ")

    assert first == second
    assert embedder.calls == 1
    assert len(memory) == 1

    for number in range(MAX_REMEMBERED + 1):
        await retriever.embed_query(f"unique query {number}")

    assert len(memory) == MAX_REMEMBERED
    assert (
        embedder.model,
        embedder.dims,
        "passenger rights",
    ) not in memory


def test_hit_truncates_long_snippet_and_includes_path():
    result = hit(
        1,
        "x" * 350,
        metadata={"path": "guides/passenger-rights.pdf"},
    )

    public = result.public()
    row = result.row()

    assert len(public["snippet"]) == 301
    assert public["snippet"].endswith("…")
    assert row["path"] == "guides/passenger-rights.pdf"
    assert row["text"] == "x" * 350
