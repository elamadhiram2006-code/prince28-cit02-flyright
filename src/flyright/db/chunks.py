"""All SQL for the chunks table."""

import random
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from flyright.db.models import Chunk, Document, Page
from flyright.ingest.chunk import Pages, Piece

# Bookkeeping keys that search filters do not need.
SKIP_KEYS = {"extract", "parser", "pages", "tables", "chars", "summary"}

# Token ranges used by the histogram.
BUCKETS = (0, 50, 100, 200, 300, 400, 600, 1000)


def chunk_metadata(document: Document) -> dict[str, Any]:
    """Copy the searchable document metadata into each chunk."""
    kept = {
        key: value
        for key, value in document.metadata_.items()
        if key not in SKIP_KEYS and value not in (None, "", [])
    }

    return {**kept, "doc_type": document.doc_type}


def percentile(values: list[int], q: float) -> int:
    """Return the value below which a fraction q of sorted values lies."""
    return values[min(len(values) - 1, int(q * len(values)))] if values else 0


class ChunkRepository:
    """Database operations for document chunks."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def pages(self, document_id: int) -> Pages:
        """Get a document's pages in reading order."""
        rows = await self.session.execute(
            select(Page.page_no, Page.text, Page.headings)
            .where(Page.document_id == document_id)
            .order_by(Page.page_no)
        )

        return [(page_no, text, list(headings or [])) for page_no, text, headings in rows]

    async def exists(self, document_id: int, strategy: str) -> bool:
        """Check whether a document already has chunks for a strategy."""
        stmt = (
            select(Chunk.id)
            .where(
                Chunk.document_id == document_id,
                Chunk.strategy == strategy,
            )
            .limit(1)
        )

        return await self.session.scalar(stmt) is not None

    async def todo(
        self,
        strategy: str,
        *,
        rebuild: bool = False,
    ) -> list[Document]:
        """Get parsed documents without chunks, or all documents when rebuilding."""
        stmt = select(Document).where(Document.doc_type != "record").order_by(Document.id)

        if not rebuild:
            done = select(Chunk.document_id).where(Chunk.strategy == strategy)
            stmt = stmt.where(Document.id.not_in(done))

        return list(await self.session.scalars(stmt))

    async def replace(
        self,
        document: Document,
        strategy: str,
        pieces: list[Piece],
    ) -> int:
        """Replace one document's chunks for a strategy in one transaction."""
        await self.session.execute(
            delete(Chunk).where(
                Chunk.document_id == document.id,
                Chunk.strategy == strategy,
            )
        )

        meta = chunk_metadata(document)

        rows = {
            piece.ordinal: Chunk(
                document_id=document.id,
                strategy=strategy,
                ordinal=piece.ordinal,
                kind=piece.kind,
                page_no=piece.page_no,
                page_end=piece.page_end,
                headings=piece.headings,
                metadata_=meta,
                tokens=piece.tokens,
                sha256=piece.sha256,
                text=piece.text,
            )
            for piece in pieces
        }

        # Insert parents first so their database IDs are available.
        self.session.add_all(rows[piece.ordinal] for piece in pieces if piece.kind == "parent")

        await self.session.flush()

        # Connect every child to its corresponding parent.
        for piece in pieces:
            if piece.parent is not None:
                rows[piece.ordinal].parent_id = rows[piece.parent].id

        self.session.add_all(rows[piece.ordinal] for piece in pieces if piece.kind != "parent")

        await self.session.commit()

        return sum(piece.kind != "parent" for piece in pieces)

    async def refresh_metadata(self, document: Document) -> None:
        """Refresh copied metadata when a document's record changes."""
        chunks = await self.session.scalars(select(Chunk).where(Chunk.document_id == document.id))

        meta = chunk_metadata(document)

        for chunk in chunks:
            chunk.metadata_ = meta

        await self.session.commit()

    async def stats(
        self,
        strategy: str,
        limit_tokens: int,
    ) -> dict[str, Any]:
        """Calculate statistics for a strategy's chunks."""
        rows = (
            await self.session.execute(
                select(Chunk.kind, Chunk.tokens, Chunk.sha256).where(Chunk.strategy == strategy)
            )
        ).all()

        sizes = sorted(token_count for kind, token_count, _ in rows if kind != "parent")

        hashes = [sha for kind, _, sha in rows if kind != "parent"]

        kinds: dict[str, int] = {}

        for kind, _, _ in rows:
            kinds[kind] = kinds.get(kind, 0) + 1

        edges = [*BUCKETS, 10**9]

        histogram = [
            sum(low <= size < high for size in sizes)
            for low, high in zip(edges, edges[1:], strict=False)
        ]

        documents = await self.session.scalar(
            select(func.count(func.distinct(Chunk.document_id))).where(Chunk.strategy == strategy)
        )

        biggest = (
            await self.session.execute(
                select(Document.title, func.count())
                .join(Chunk, Chunk.document_id == Document.id)
                .where(
                    Chunk.strategy == strategy,
                    Chunk.kind != "parent",
                )
                .group_by(Document.id)
                .order_by(func.count().desc())
                .limit(1)
            )
        ).first()

        return {
            "strategy": strategy,
            "documents": documents or 0,
            "biggest": (
                f"{biggest[0][:40]} ({biggest[1] * 100 // len(sizes)}%)" if biggest else ""
            ),
            "chunks": len(sizes),
            "parents": kinds.pop("parent", 0),
            "kinds": kinds,
            "tokens": sum(sizes),
            "min": sizes[0] if sizes else 0,
            "p10": percentile(sizes, 0.10),
            "median": percentile(sizes, 0.50),
            "p90": percentile(sizes, 0.90),
            "max": sizes[-1] if sizes else 0,
            "tiny": sum(size < 20 for size in sizes),
            "over": sum(size > limit_tokens for size in sizes),
            "duplicates": len(hashes) - len(set(hashes)),
            "histogram": histogram,
        }

    async def sample(
        self,
        strategy: str,
        count: int,
        seed: int,
    ) -> list[dict[str, Any]]:
        """Select reproducible random chunks for inspection."""
        ids = list(
            await self.session.scalars(
                select(Chunk.id)
                .where(
                    Chunk.strategy == strategy,
                    Chunk.kind != "parent",
                )
                .order_by(Chunk.id)
            )
        )

        chosen = random.Random(seed).sample(
            ids,
            min(count, len(ids)),
        )

        rows = await self.session.execute(
            select(Chunk, Document.title)
            .join(Document, Document.id == Chunk.document_id)
            .where(Chunk.id.in_(chosen))
            .order_by(Chunk.id)
        )

        return [
            {
                "id": chunk.id,
                "document": title,
                "page": chunk.page_no,
                "headings": chunk.headings,
                "kind": chunk.kind,
                "tokens": chunk.tokens,
                "text": chunk.text,
            }
            for chunk, title in rows
        ]
