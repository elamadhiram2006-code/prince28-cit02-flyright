import re

import pytest
from fastapi.testclient import TestClient

from flyright.api.deps import (
    get_gateway,
    get_ingest_repo,
    get_manifest,
    get_queue,
    get_repo,
    get_retriever,
    get_usage_repo,
)
from flyright.api.main import create_app
from flyright.config import Settings
from flyright.llm.gateway import FakeLLM, LLMGateway
from tests.unit.helpers import hit

SAMPLE = [
    {"id": "001", "title": "Alpha guideline", "year": 2023},
    {"id": "002", "title": "Beta circular", "year": 2024},
    {"id": "003", "title": "Gamma notice", "year": 2025},
]

INGEST_MANIFEST = [
    {
        "url": "https://example.com/alpha.pdf",
        "source": "example",
        "title": "Alpha guideline",
        "sha256": "a" * 64,
        "status": "downloaded",
        "path": "data/alpha.pdf",
    },
    {
        "url": "https://example.com/beta.pdf",
        "source": "example",
        "title": "Beta circular",
        "sha256": "b" * 64,
        "status": "downloaded",
        "path": "data/beta.pdf",
    },
]


class FakeRepository:
    def __init__(self):
        self.records = SAMPLE

    async def list(self, q=None, limit=10, filters=None):
        records = self.records

        if q:
            records = [record for record in records if q.lower() in str(record).lower()]

        for key in filters or {}:
            if not re.fullmatch(r"[a-z_][a-z0-9_]{0,40}", key):
                raise ValueError(f"Invalid filter key: {key}")

        for key, value in (filters or {}).items():
            records = [record for record in records if str(record.get(key)) == value]

        return len(records), records[:limit]

    async def get(self, document_id):
        return next(
            (record for record in self.records if record["id"] == document_id),
            None,
        )


class FakeUsage:
    async def by_day(self, days=7):
        return [
            {
                "day": "2026-11-25",
                "calls": 3,
                "errors": 1,
                "fallbacks": 1,
                "tokens_in": 300,
                "tokens_out": 120,
                "cost_inr": 0.0642,
            }
        ]


class FakeIngestRepository:
    def __init__(self):
        self.records = []
        self.failed = []
        self.job_id = "test-ingest-job"
        self.next_item_id = 1

    async def known_ids(self):
        return set()

    async def create(self, records):
        self.records = records
        self.next_item_id = len(records) + 1
        return self.job_id

    async def open_item_ids(self, job_id=None):
        return list(range(1, self.next_item_id))

    async def progress(self, job_id):
        if job_id != self.job_id:
            return {
                "job_id": job_id,
                "total": 0,
                "queued": 0,
                "running": 0,
                "done": 0,
                "skipped": 0,
                "failed": 0,
            }

        return {
            "job_id": job_id,
            "total": len(self.records),
            "queued": len(self.records),
            "running": 0,
            "done": 0,
            "skipped": 0,
            "failed": 0,
        }

    async def dead_letter(self, job_id=None):
        return [item for item in self.failed if job_id is None or item.get("job_id") == job_id]

    async def failed_records(self, job_id=None):
        return [
            item["record"] for item in self.failed if job_id is None or item.get("job_id") == job_id
        ]


class FakeQueue:
    def __init__(self):
        self.item_ids = []

    async def put(self, item_ids):
        self.item_ids.extend(item_ids)
        return len(item_ids)

    async def close(self):
        pass


class FakeRetriever:
    def __init__(self):
        self.hits = [
            hit(1, "Passengers may be entitled to compensation."),
            hit(2, "Airlines must provide assistance to eligible passengers."),
        ]
        self.seen = {}
        self.error = None
        self.settings = None

    async def search(self, query, k=5, filters=None, **options):
        self.seen = {
            "query": query,
            "k": k,
            "filters": filters or {},
        }

        if self.error is not None:
            raise self.error

        return self.hits[:k]


@pytest.fixture
def llm():
    return FakeLLM()


@pytest.fixture
def fake_ingest_repo():
    return FakeIngestRepository()


@pytest.fixture
def fake_queue():
    return FakeQueue()


@pytest.fixture
def retriever():
    return FakeRetriever()


@pytest.fixture
def client(tmp_path, llm, fake_ingest_repo, fake_queue, retriever):
    settings = Settings(
        app_env="ci",
        data_file=tmp_path / "records.json",
        admin_token="test-admin",
    )
    app = create_app(settings)

    app.dependency_overrides[get_repo] = FakeRepository
    app.dependency_overrides[get_gateway] = lambda: LLMGateway([llm])
    app.dependency_overrides[get_usage_repo] = lambda: FakeUsage()
    app.dependency_overrides[get_ingest_repo] = lambda: fake_ingest_repo
    app.dependency_overrides[get_queue] = lambda: fake_queue
    app.dependency_overrides[get_manifest] = lambda: INGEST_MANIFEST
    app.dependency_overrides[get_retriever] = lambda: retriever

    with TestClient(app) as test_client:
        yield test_client

    app.dependency_overrides.clear()
