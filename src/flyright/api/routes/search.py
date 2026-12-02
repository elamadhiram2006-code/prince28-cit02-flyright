"""Vector search API endpoint."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request

from flyright.api.deps import RetrieverDep
from flyright.db.repository import FILTER_KEY
from flyright.ingest.embed import EmbeddingError

router = APIRouter(tags=["search"])

RESERVED = {"q", "k"}


def read_filters(
    request: Request,
    reserved: set[str] = RESERVED,
) -> dict[str, str]:
    """Read and validate metadata filters from query parameters."""
    filters: dict[str, str] = {}

    for key, value in request.query_params.items():
        if key in reserved:
            continue

        if not FILTER_KEY.fullmatch(key):
            raise HTTPException(
                status_code=400,
                detail=f"Invalid filter name: {key}",
            )

        filters[key] = value

    return filters


@router.get("/search")
async def search(
    request: Request,
    retriever: RetrieverDep,
    q: Annotated[str, Query(min_length=2, max_length=500)],
    k: Annotated[int, Query(ge=1, le=20)] = 5,
) -> dict:
    """Search indexed chunks using a natural-language question."""
    filters = read_filters(request)

    try:
        results = await retriever.search(q, k=k, filters=filters)
    except EmbeddingError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"The embedding model failed: {exc}",
        ) from exc

    return {
        "query": q,
        "filters": filters,
        "count": len(results),
        "results": [hit.public() for hit in results],
    }
