"""Integration tests for ingestion jobs and worker state transitions."""

from types import SimpleNamespace

import pytest
from arq import Retry
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from flyright.config import Settings
from flyright.db.ingest_jobs import IngestRepository
from flyright.db.models import Chunk, Document, IngestItem
from flyright.workers import main as worker_main
from flyright.workers.ingest import Permanent, ingest_document


@pytest.fixture
async def ingest_db(database_url):
    engine = create_async_engine(database_url)
    session_factory = async_sessionmaker(
        engine,
        expire_on_commit=False,
    )
    try:
        yield session_factory
    finally:
        await engine.dispose()


async def create_item(session_factory, record=None):
    async with session_factory() as session:
        repository = IngestRepository(session)
        job_id = await repository.create([record or {"url": "https://example.com/test.pdf"}])
        item_id = await session.scalar(select(IngestItem.id).where(IngestItem.job_id == job_id))
        return job_id, item_id


async def read_item(session_factory, item_id):
    async with session_factory() as session:
        return await session.get(IngestItem, item_id)


def worker_context(session_factory):
    return {
        "settings": Settings(
            app_env="ci",
            database_url="postgresql+asyncpg://localhost/test",
            ingest_max_tries=3,
            _env_file=None,
        ),
        "sessionmaker": session_factory,
    }


@pytest.mark.asyncio
async def test_successful_ingestion_is_idempotent(ingest_db, monkeypatch):
    _, item_id = await create_item(ingest_db)
    calls = []

    async def successful_process(ctx, session, item):
        calls.append(item.id)
        return "done", 2

    monkeypatch.setattr(
        "flyright.workers.ingest.process",
        successful_process,
    )
    ctx = worker_context(ingest_db)

    assert await ingest_document(ctx, item_id) == "done"
    assert await ingest_document(ctx, item_id) == "ignored"

    item = await read_item(ingest_db, item_id)
    assert item.status == "done"
    assert item.attempts == 1
    assert item.pages == 2
    assert calls == [item_id]


@pytest.mark.asyncio
async def test_permanent_failure_is_not_retried(ingest_db, monkeypatch):
    _, item_id = await create_item(ingest_db)

    async def permanent_process(ctx, session, item):
        raise Permanent("Unsupported document format")

    monkeypatch.setattr(
        "flyright.workers.ingest.process",
        permanent_process,
    )

    result = await ingest_document(worker_context(ingest_db), item_id)
    item = await read_item(ingest_db, item_id)

    assert result == "failed"
    assert item.status == "failed"
    assert item.attempts == 1
    assert item.error == "Unsupported document format"


@pytest.mark.asyncio
async def test_temporary_failure_is_retried(ingest_db, monkeypatch):
    _, item_id = await create_item(ingest_db)

    async def temporary_process(ctx, session, item):
        raise RuntimeError("Temporary network failure")

    monkeypatch.setattr(
        "flyright.workers.ingest.process",
        temporary_process,
    )

    with pytest.raises(Retry):
        await ingest_document(worker_context(ingest_db), item_id)

    item = await read_item(ingest_db, item_id)
    assert item.status == "queued"
    assert item.attempts == 1
    assert item.error == "Temporary network failure"


@pytest.mark.asyncio
async def test_worker_recovery_finds_abandoned_items(ingest_db):
    async with ingest_db() as session:
        repository = IngestRepository(session)
        job_id = await repository.create(
            [
                {"url": "https://example.com/first.pdf"},
                {"url": "https://example.com/second.pdf"},
            ]
        )
        item_ids = list(
            await session.scalars(
                select(IngestItem.id).where(IngestItem.job_id == job_id).order_by(IngestItem.id)
            )
        )

    first_id, second_id = item_ids

    async with ingest_db() as session:
        second = await session.get(IngestItem, second_id)
        second.status = "running"
        second.attempts = 1
        await session.commit()

    async with ingest_db() as session:
        repository = IngestRepository(session)
        recovered_ids = await repository.open_item_ids(job_id)

    assert set(recovered_ids) == {first_id, second_id}


@pytest.mark.asyncio
async def test_failed_extraction_still_chunks_and_later_refreshes_metadata(
    ingest_db,
    database_url,
    tmp_path,
    monkeypatch,
):
    """Failed extraction must not prevent chunking or embedding."""
    document_path = tmp_path / "fees.md"
    document_path.write_text(
        "# Fee rules\n\nFees change in 2024. The fee is fixed according to the published rules.",
        encoding="utf-8",
    )

    settings = Settings(
        app_env="ci",
        database_url=database_url,
        manifest_file=tmp_path / "data" / "manifest.jsonl",
        chunk_strategy="structure",
        chunk_tokens=100,
        chunk_overlap=20,
        ingest_max_tries=3,
        _env_file=None,
    )

    ctx = {
        "settings": settings,
        "sessionmaker": ingest_db,
        "http": None,
        "gateway": None,
        "embedder": object(),
        "extract": {
            "version": "extract_v1",
            "chars": 2000,
            "schema": False,
        },
    }

    record = {
        "url": "https://x.test/fees.md",
        "source": "x",
        "licence": "CC BY 4.0",
        "via": "http",
        "path": str(document_path),
        "sha256": "0" * 64,
        "status": "downloaded",
    }

    calls = 0
    embedding_calls = []

    async def fake_embed_chunks(session, embedder, strategy, **kwargs):
        embedding_calls.append(
            {
                "embedder": embedder,
                "strategy": strategy,
                "document_id": kwargs.get("document_id"),
            }
        )
        return {"embedded": 1, "tokens": 20, "batches": 1}

    async def fake_extract(session, gateway, document_id, **kwargs):
        nonlocal calls
        calls += 1

        document = await session.get(Document, document_id)
        metadata = dict(document.metadata_ or {})
        metadata["extract_prompt_version"] = "extract_v1"

        if calls == 1:
            metadata["extract_status"] = "failed"
            metadata["extract_error"] = "Simulated extraction failure"
            document.metadata_ = metadata
            await session.commit()

            return SimpleNamespace(
                status="failed",
                error="Simulated extraction failure",
            )

        metadata["extract_status"] = "success"
        metadata["extract_attempts"] = 1
        metadata["doc_kind"] = "guideline"
        metadata["extract"] = {
            "doc_kind": "guideline",
            "topics": ["fees"],
        }
        document.metadata_ = metadata
        await session.commit()

        return SimpleNamespace(
            status="success",
            error="",
        )

    monkeypatch.setattr(
        "flyright.workers.ingest.extract",
        fake_extract,
    )
    monkeypatch.setattr(
        "flyright.workers.ingest.embed_chunks",
        fake_embed_chunks,
    )

    # First run: extraction fails, but the document must still be chunked and embedded.
    _, first_item = await create_item(ingest_db, record)

    assert await ingest_document(ctx, first_item) == "failed"
    first_state = await read_item(ingest_db, first_item)
    assert first_state.error.startswith("extract:")

    async with ingest_db() as session:
        document = await session.scalar(select(Document).where(Document.title == "Fee rules"))
        assert document is not None

        first_chunks = list(
            await session.scalars(
                select(Chunk).where(Chunk.document_id == document.id).order_by(Chunk.id)
            )
        )

        assert first_chunks
        first_chunk_ids = [chunk.id for chunk in first_chunks]
        document_id = document.id

    # Second run: extraction succeeds and refreshes existing chunk metadata.
    _, second_item = await create_item(ingest_db, record)

    assert await ingest_document(ctx, second_item) == "done"

    async with ingest_db() as session:
        refreshed_chunks = list(
            await session.scalars(
                select(Chunk).where(Chunk.document_id == document_id).order_by(Chunk.id)
            )
        )

    assert len(refreshed_chunks) == len(first_chunk_ids)
    assert [chunk.id for chunk in refreshed_chunks] == first_chunk_ids
    assert all(chunk.metadata_["doc_kind"] == "guideline" for chunk in refreshed_chunks)
    assert calls == 2

    # Both attempts must request embeddings for this exact document.
    assert len(embedding_calls) == 2
    assert all(call["document_id"] == document_id for call in embedding_calls)
    assert all(call["embedder"] is ctx["embedder"] for call in embedding_calls)
    assert all(call["strategy"] == settings.chunk_strategy for call in embedding_calls)


@pytest.mark.asyncio
async def test_worker_startup_recovers_all_20_unfinished_items(ingest_db, monkeypatch):
    async with ingest_db() as session:
        repository = IngestRepository(session)
        job_id = await repository.create(
            [{"url": f"https://example.com/document-{number}.pdf"} for number in range(20)]
        )
        item_ids = list(
            await session.scalars(
                select(IngestItem.id).where(IngestItem.job_id == job_id).order_by(IngestItem.id)
            )
        )

        # Simulate a worker stopping while half its items are running.
        for item_id in item_ids[:10]:
            item = await session.get(IngestItem, item_id)
            item.status = "running"
            item.attempts = 1

        await session.commit()

    queued_ids = []

    class FakeQueue:
        def __init__(self, redis):
            pass

        async def put(self, ids):
            queued_ids.extend(ids)
            return len(ids)

    monkeypatch.setattr(worker_main, "make_engine", lambda settings: object())
    monkeypatch.setattr(worker_main, "make_sessionmaker", lambda engine: ingest_db)
    monkeypatch.setattr(worker_main, "make_client", lambda concurrency: object())
    monkeypatch.setattr(worker_main, "build_gateway", lambda settings, recorder: object())
    monkeypatch.setattr(worker_main, "build_embedder", lambda settings: None)
    monkeypatch.setattr(worker_main, "make_recorder", lambda factory: object())
    monkeypatch.setattr(worker_main, "setup_logging", lambda level: None)
    monkeypatch.setattr(worker_main, "Queue", FakeQueue)

    ctx = worker_context(ingest_db)
    ctx["redis"] = object()

    await worker_main.startup(ctx)

    assert set(item_ids).issubset(set(queued_ids))
    assert ctx["embedder"] is None
