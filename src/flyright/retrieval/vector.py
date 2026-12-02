"""Vector search using pgvector and PostgreSQL."""

from dataclasses import asdict, dataclass, field
from typing import Any

from sqlalchemy import or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from flyright.db.models import Chunk, Document
from flyright.db.repository import _value_candidates

_VERSION: dict[str, tuple[int, ...]] = {}


@dataclass
class Hit:
    """A retrieved chunk with its source and relevance score."""

    chunk_id: int
    document_id: int
    document: str
    url: str | None
    page_no: int
    page_end: int
    headings: list[str]
    kind: str
    text: str
    score: float
    metadata: dict[str, Any] = field(default_factory=dict)
    parent_id: int | None = None
    ranks: dict[str, int] = field(default_factory=dict)

    @property
    def path(self) -> str:
        """Return the source document path."""
        return str(self.metadata.get("path", ""))

    def row(self) -> dict[str, Any]:
        """Return the complete hit as a dictionary."""
        return {**asdict(self), "path": self.path}

    def public(self, snippet: int = 300) -> dict[str, Any]:
        """Return a safe API representation without exposing full chunk text."""
        result = {
            "chunk_id": self.chunk_id,
            "document": self.document,
            "url": self.url,
            "page": self.page_no,
            "headings": self.headings,
            "kind": self.kind,
            "score": round(self.score, 4),
            "snippet": self.text[:snippet] + ("…" if len(self.text) > snippet else ""),
        }

        if self.ranks:
            result["ranks"] = self.ranks

        return result


def to_hit(chunk: Chunk, title: str, url: str | None, score: float) -> Hit:
    """Convert a database chunk into a retrieval hit."""
    return Hit(
        chunk_id=chunk.id,
        document_id=chunk.document_id,
        document=title,
        url=url,
        page_no=chunk.page_no,
        page_end=chunk.page_end,
        headings=list(chunk.headings or []),
        kind=chunk.kind,
        text=chunk.text,
        score=score,
        metadata=dict(chunk.metadata_ or {}),
        parent_id=chunk.parent_id,
    )


def with_filters(stmt: Any, filters: dict[str, str] | None) -> Any:
    """Apply typed JSONB metadata filters to a search statement."""
    for key, value in (filters or {}).items():
        candidates = _value_candidates(value)
        stmt = stmt.where(or_(*(Chunk.metadata_.contains({key: item}) for item in candidates)))

    return stmt


async def pgvector_version(session: AsyncSession) -> tuple[int, ...]:
    """Return the installed pgvector extension version."""
    if "v" not in _VERSION:
        version = await session.scalar(
            text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
        )

        if not version:
            _VERSION["v"] = (0,)
        else:
            _VERSION["v"] = tuple(
                int(part) for part in str(version).split(".") if part.isdigit()
            ) or (0,)

    return _VERSION["v"]


async def index_embeddings(
    session: AsyncSession,
    model: str,
    dims: int,
    strategy: str,
    document_id: int | None = None,
) -> int:
    """Copy cached embedding vectors onto matching chunks."""
    result = await session.execute(
        text(
            """
            UPDATE chunks AS c
            SET embedding = CAST(e.vector AS vector)
            FROM embedding_cache AS e
            WHERE e.sha256 = c.sha256
              AND e.model = :model
              AND e.dims = :dims
              AND c.strategy = :strategy
              AND c.kind <> 'parent'
              AND c.embedding IS NULL
              AND (
                  CAST(:document_id AS integer) IS NULL
                  OR c.document_id = :document_id
              )
            """
        ),
        {
            "model": model,
            "dims": dims,
            "strategy": strategy,
            "document_id": document_id,
        },
    )

    await session.commit()
    return result.rowcount or 0


async def clear_embeddings(session: AsyncSession) -> int:
    """Clear all chunk embeddings."""
    result = await session.execute(text("UPDATE chunks SET embedding = NULL"))
    await session.commit()
    return result.rowcount or 0


async def vector_search(
    session: AsyncSession,
    query: list[float],
    *,
    strategy: str,
    k: int = 5,
    filters: dict[str, str] | None = None,
    ef_search: int | None = None,
) -> list[Hit]:
    """Find the nearest chunks using cosine distance."""
    if ef_search is not None:
        await session.execute(text(f"SET LOCAL hnsw.ef_search = {int(ef_search)}"))

    if filters and await pgvector_version(session) >= (0, 8):
        await session.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))

    distance = Chunk.embedding.cosine_distance(query)

    stmt = (
        select(
            Chunk,
            Document.title,
            Document.source_url,
            distance.label("distance"),
        )
        .join(Document, Chunk.document_id == Document.id)
        .where(
            Chunk.embedding.is_not(None),
            Chunk.strategy == strategy,
        )
        .order_by(distance)
        .limit(k)
    )

    stmt = with_filters(stmt, filters)
    rows = (await session.execute(stmt)).all()

    return [
        to_hit(chunk, title, url, 1.0 - float(distance_value))
        for chunk, title, url, distance_value in rows
    ]
