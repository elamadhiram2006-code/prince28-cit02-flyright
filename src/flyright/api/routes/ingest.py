"""Ingestion API endpoints."""

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from flyright.api.deps import AdminDep, IngestRepoDep, ManifestDep, QueueDep
from flyright.workers.ingest import plan

router = APIRouter(prefix="/v1/ingest", tags=["Ingestion"])


class IngestRequest(BaseModel):
    """Options for starting an ingestion job."""

    limit: int = Field(default=20, ge=1, le=2000)
    source: str = ""
    retry_failed: bool = False


@router.post("")
async def start_ingestion(
    payload: IngestRequest,
    repository: IngestRepoDep,
    manifest: ManifestDep,
    queue: QueueDep,
    _admin: AdminDep,
):
    """Create an ingestion job and enqueue its items."""
    records = plan(
        manifest,
        await repository.known_ids(),
        source=payload.source,
        limit=payload.limit,
    )

    if payload.retry_failed:
        failed = await repository.failed_records()
        selected_hashes = {record.get("sha256") or record.get("url") for record in records}

        for record in failed:
            if len(records) >= payload.limit:
                break

            source_matches = not payload.source or record.get("source") == payload.source
            record_hash = record.get("sha256") or record.get("url")

            if source_matches and record_hash not in selected_hashes:
                records.append(record)
                selected_hashes.add(record_hash)

    if not records:
        return JSONResponse(
            status_code=200,
            content={
                "job_id": None,
                "queued": 0,
                "message": "No documents need ingestion.",
            },
        )

    job_id = await repository.create(records)
    item_ids = await repository.open_item_ids(job_id)

    try:
        await queue.put(item_ids)
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail="The ingestion job was created but could not be queued.",
        ) from exc

    return JSONResponse(
        status_code=202,
        content={
            "job_id": job_id,
            "queued": len(item_ids),
            "status": "queued",
        },
    )


@router.get("/dead-letter")
async def get_dead_letter(
    repository: IngestRepoDep,
    job_id: str | None = Query(default=None),
):
    """List failed ingestion items, optionally for one job."""
    return {"items": await repository.dead_letter(job_id)}


@router.get("/{job_id}")
async def get_ingestion_progress(
    job_id: str,
    repository: IngestRepoDep,
):
    """Return progress counts for an ingestion job."""
    progress = await repository.progress(job_id)

    if progress["total"] == 0:
        raise HTTPException(status_code=404, detail="Ingestion job not found.")

    return progress
