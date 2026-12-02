"""Integration tests for the PostgreSQL embedding cache."""

import pytest
from sqlalchemy import func, select

from flyright.config import Settings
from flyright.db.chunks import ChunkRepository
from flyright.db.models import Document, EmbeddingCache, Page
from flyright.db.session import make_engine, make_sessionmaker
from flyright.ingest.chunk import Piece
from flyright.ingest.embed import FakeEmbedder, cache_counts, embed_chunks


@pytest.fixture
async def session(database_url):
    settings = Settings(
        app_env="ci",
        database_url=database_url,
        _env_file=None,
    )
    engine = make_engine(settings)

    async with make_sessionmaker(engine)() as db:
        yield db

    await engine.dispose()


async def chunked(session, key: str, texts: list[str]) -> Document:
    document = Document(
        external_id=f"f-{key * 20}",
        title=f"Doc {key}",
        doc_type="text",
        sha256=key * 64,
        metadata_={},
        pages=[
            Page(
                page_no=1,
                text="\n\n".join(texts),
                headings=[],
            )
        ],
    )

    session.add(document)
    await session.commit()

    pieces = [Piece(i, "text", text, 1, 1) for i, text in enumerate(texts)]

    await ChunkRepository(session).replace(document, "fixed", pieces)
    return document


async def cached(session):
    return await session.scalar(select(func.count()).select_from(EmbeddingCache))


@pytest.mark.asyncio
async def test_same_text_is_embedded_once_across_documents(session):
    cache_before = await cached(session)

    await chunked(
        session,
        "a",
        ["alpha one", "bravo two"],
    )
    await chunked(
        session,
        "b",
        ["alpha one", "charlie three", "delta four"],
    )

    embedder = FakeEmbedder()

    result = await embed_chunks(
        session,
        embedder,
        "fixed",
        batch=2,
    )

    assert result == {
        "embedded": 4,
        "tokens": 9,
        "batches": 2,
    }
    assert embedder.calls == 2
    assert await cached(session) == cache_before + 4

    second = await embed_chunks(
        session,
        embedder,
        "fixed",
        batch=2,
    )

    assert second == {
        "embedded": 0,
        "tokens": 0,
        "batches": 0,
    }
    assert embedder.calls == 2

    counts = await cache_counts(session, embedder, "fixed")

    assert counts["cached"] == counts["texts"]
    assert counts["missing"] == 0

    row = await session.scalar(select(EmbeddingCache).where(EmbeddingCache.model == "fake-embed"))
    assert len(row.vector) == 64
    assert row.model == "fake-embed"


@pytest.mark.asyncio
async def test_cache_is_separate_for_each_model_and_dimension(session):
    document = await chunked(
        session,
        "c",
        ["echo five", "foxtrot six", "golf seven", "hotel eight"],
    )

    cache_before = await cached(session)

    first = FakeEmbedder(model="fake-embed", dims=64)
    second = FakeEmbedder(model="another-embed", dims=32)

    await embed_chunks(
        session,
        first,
        "fixed",
        batch=2,
        document_id=document.id,
    )
    await embed_chunks(
        session,
        second,
        "fixed",
        batch=2,
        document_id=document.id,
    )

    assert first.calls == 2
    assert second.calls == 2
    assert await cached(session) == cache_before + 8


@pytest.mark.asyncio
async def test_limit_document_filter_and_parent_chunks(session):
    first = await chunked(
        session,
        "d",
        ["india nine", "juliet ten"],
    )
    second = await chunked(
        session,
        "e",
        ["kilo eleven", "lima twelve"],
    )

    cache_before = await cached(session)

    parent_text = "this parent chunk must never be embedded"

    pieces = [
        Piece(0, "parent", parent_text, 1, 1),
        Piece(1, "text", "kilo eleven", 1, 1, parent=0),
        Piece(2, "text", "lima twelve", 1, 1, parent=0),
    ]

    await ChunkRepository(session).replace(second, "fixed", pieces)

    embedder = FakeEmbedder()

    result = await embed_chunks(
        session,
        embedder,
        "fixed",
        batch=2,
        limit=2,
        document_id=second.id,
    )

    assert result["embedded"] == 2
    assert parent_text not in embedder.texts

    result = await embed_chunks(
        session,
        embedder,
        "fixed",
        batch=2,
        document_id=first.id,
    )

    assert result["embedded"] == 2
    assert len(embedder.texts) == 4
    assert parent_text not in embedder.texts
    assert await cached(session) == cache_before + 4
