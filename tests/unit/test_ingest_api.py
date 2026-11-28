from fastapi import HTTPException

from flyright.api.deps import get_manifest, get_queue

ADMIN_HEADERS = {"X-Admin-Token": "test-admin"}


def test_ingest_requires_admin(client):
    response = client.post("/v1/ingest", json={})

    assert response.status_code == 401


def test_ingest_creates_job_and_queues_items(client, fake_ingest_repo, fake_queue):
    response = client.post(
        "/v1/ingest",
        json={},
        headers=ADMIN_HEADERS,
    )

    assert response.status_code == 202
    assert response.json()["job_id"] == fake_ingest_repo.job_id
    assert response.json()["queued"] == 2
    assert len(fake_queue.item_ids) == 2


def test_ingest_returns_ok_when_no_documents(client):
    client.app.dependency_overrides[get_manifest] = lambda: []

    response = client.post(
        "/v1/ingest",
        json={},
        headers=ADMIN_HEADERS,
    )

    assert response.status_code == 200
    assert response.json()["queued"] == 0


def test_ingest_respects_source_and_limit(client, fake_ingest_repo):
    response = client.post(
        "/v1/ingest",
        json={"source": "example", "limit": 1},
        headers=ADMIN_HEADERS,
    )

    assert response.status_code == 202
    assert len(fake_ingest_repo.records) == 1
    assert fake_ingest_repo.records[0]["source"] == "example"


def test_ingest_can_retry_failed_records(
    client,
    fake_ingest_repo,
):
    failed_record = {
        "url": "https://example.com/failed.pdf",
        "source": "example",
        "title": "Previously failed document",
        "sha256": "c" * 64,
        "status": "downloaded",
    }
    fake_ingest_repo.failed = [
        {
            "job_id": "old-job",
            "record": failed_record,
        }
    ]
    client.app.dependency_overrides[get_manifest] = lambda: []

    response = client.post(
        "/v1/ingest",
        json={"retry_failed": True},
        headers=ADMIN_HEADERS,
    )

    assert response.status_code == 202
    assert fake_ingest_repo.records == [failed_record]


def test_ingest_progress(client):
    start = client.post(
        "/v1/ingest",
        json={},
        headers=ADMIN_HEADERS,
    )
    job_id = start.json()["job_id"]

    response = client.get(f"/v1/ingest/{job_id}")

    assert response.status_code == 200
    assert response.json()["total"] == 2
    assert response.json()["queued"] == 2


def test_ingest_dead_letter(client, fake_ingest_repo):
    fake_ingest_repo.failed = [
        {
            "id": 10,
            "job_id": "old-job",
            "record": {"title": "Failed document"},
            "attempts": 3,
            "error": "Parsing failed",
        }
    ]

    response = client.get("/v1/ingest/dead-letter")

    assert response.status_code == 200
    assert len(response.json()["items"]) == 1
    assert response.json()["items"][0]["error"] == "Parsing failed"


def test_ingest_returns_503_when_queue_unavailable(client):
    def unavailable_queue():
        raise HTTPException(
            status_code=503,
            detail="Ingestion queue is unavailable.",
        )

    client.app.dependency_overrides[get_queue] = unavailable_queue

    response = client.post(
        "/v1/ingest",
        json={},
        headers=ADMIN_HEADERS,
    )

    assert response.status_code == 503


def test_health_works_when_queue_is_unavailable(client):
    def unavailable_queue():
        raise HTTPException(
            status_code=503,
            detail="Ingestion queue is unavailable.",
        )

    client.app.dependency_overrides[get_queue] = unavailable_queue

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"
