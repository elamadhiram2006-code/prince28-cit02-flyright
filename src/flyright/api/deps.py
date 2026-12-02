"""Application dependencies."""

import hmac
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from flyright.config import Settings, get_settings
from flyright.db.ingest_jobs import IngestRepository
from flyright.db.llm_calls import UsageRepository
from flyright.db.repository import DocumentRepository
from flyright.ingest.embed import Embedder
from flyright.llm.gateway import LLMGateway
from flyright.retrieval.retriever import Retriever
from flyright.workers.queue import Queue


def get_app_settings() -> Settings:
    """Return application settings."""
    return get_settings()


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Provide a database session."""
    session_factory = request.app.state.session_factory

    async with session_factory() as session:
        yield session


async def get_repo(
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> DocumentRepository:
    """Provide the document repository."""
    return DocumentRepository(session)


def get_gateway(request: Request) -> LLMGateway:
    """Provide the configured LLM gateway."""
    return request.app.state.gateway


def get_embedder(request: Request) -> Embedder:
    """Provide the configured embedding model."""
    embedder = getattr(request.app.state, "embedder", None)

    if embedder is None:
        raise HTTPException(
            status_code=503,
            detail="No embedding model is configured: set GEMINI_API_KEY.",
        )

    return embedder


async def get_retriever(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    embedder: Annotated[Embedder, Depends(get_embedder)],
) -> Retriever:
    """Provide a retriever for the current request."""
    return Retriever(
        session,
        embedder,
        request.app.state.settings,
        request.app.state.query_vectors,
    )


async def get_usage_repo(
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> UsageRepository:
    """Provide the usage repository."""
    return UsageRepository(session)


async def get_ingest_repo(
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> IngestRepository:
    """Provide the ingestion repository."""
    return IngestRepository(session)


def get_queue(request: Request) -> Queue:
    """Provide the application Redis queue."""
    queue = getattr(request.app.state, "queue", None)

    if queue is None:
        raise HTTPException(
            status_code=503,
            detail="Ingestion queue is unavailable.",
        )

    return queue


def get_manifest(settings: Annotated[Settings, Depends(get_app_settings)]) -> list[dict]:
    """Read ingestion records from the JSONL manifest."""
    path = Path(settings.manifest_file)

    try:
        with path.open(encoding="utf-8") as manifest_file:
            return [json.loads(line) for line in manifest_file if line.strip()]
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=503,
            detail="Ingestion manifest is unavailable or invalid.",
        ) from exc


def require_admin(request: Request) -> None:
    """Require a valid admin token."""
    expected = request.app.state.settings.admin_token

    if not expected:
        raise HTTPException(
            status_code=503,
            detail="Admin authentication is not configured.",
        )

    supplied = request.headers.get("X-Admin-Token", "")
    authorization = request.headers.get("Authorization", "")

    if authorization.startswith("Bearer "):
        supplied = authorization.removeprefix("Bearer ").strip()

    if not hmac.compare_digest(supplied, expected):
        raise HTTPException(
            status_code=401,
            detail="Invalid or missing admin token.",
        )


SettingsDep = Annotated[Settings, Depends(get_app_settings)]
GatewayDep = Annotated[LLMGateway, Depends(get_gateway)]
RetrieverDep = Annotated[Retriever, Depends(get_retriever)]
UsageDep = Annotated[UsageRepository, Depends(get_usage_repo)]
IngestRepoDep = Annotated[IngestRepository, Depends(get_ingest_repo)]
QueueDep = Annotated[Queue, Depends(get_queue)]
ManifestDep = Annotated[list[dict], Depends(get_manifest)]
AdminDep = Annotated[None, Depends(require_admin)]
