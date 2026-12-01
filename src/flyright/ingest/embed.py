"""Turn text into vectors: in batches, at a polite pace, and never twice for the same text.

ApiEmbedder: any OpenAI-compatible /embeddings endpoint (Gemini by default).
LocalEmbedder: a small model on your own CPU (optional package: fastembed).
FakeEmbedder: for tests and CI, with no network and no bill.

The embedding_cache table holds one row per (text, model, size).
"""

import asyncio
import hashlib
import math
import re
import time
from collections.abc import Awaitable, Callable
from typing import Protocol

import httpx
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from flyright.config import Settings
from flyright.db.models import Chunk, EmbeddingCache

RETRYABLE = {408, 425, 429, 500, 502, 503, 504}
MAX_INPUT_CHARS = 8000

TEMPLATES = {
    "gemini-embedding-2": (
        "title: none | text: {text}",
        "task: search result | query: {text}",
    ),
}


class EmbeddingError(Exception):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class Embedder(Protocol):
    model: str
    dims: int

    async def embed(
        self,
        texts: list[str],
        *,
        query: bool = False,
    ) -> list[list[float]]: ...


def fit(vector: list[float], dims: int) -> list[float]:
    """Keep the first dims numbers and normalize the vector to length 1."""
    if len(vector) < dims:
        raise EmbeddingError(f"the model returned {len(vector)} numbers, EMBED_DIMS wants {dims}")

    cut = [float(value) for value in vector[:dims]]
    norm = math.sqrt(math.sumprod(cut, cut)) or 1.0
    return [value / norm for value in cut]


def cosine(a: list[float], b: list[float]) -> float:
    """For normalized vectors, cosine similarity is the dot product."""
    if len(a) != len(b):
        raise ValueError("vectors must have the same dimensions")
    return math.sumprod(a, b)


class ApiEmbedder:
    """Embed text through an OpenAI-compatible embeddings API."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        dims: int,
        *,
        batch: int = 16,
        timeout: float = 30.0,
        max_attempts: int = 4,
        client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.model = model
        self.dims = dims
        self.batch = max(1, batch)
        self.requests = 0
        self._max_attempts = max(1, max_attempts)
        self._sleep = sleep
        self._client = client or httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout,
        )

    def _prepare(self, text: str, query: bool) -> str:
        document, question = TEMPLATES.get(self.model, ("{text}", "{text}"))
        template = question if query else document
        return template.format(text=text[:MAX_INPUT_CHARS])

    async def _post(self, inputs: list[str]) -> list[list[float]]:
        body = {
            "model": self.model,
            "input": inputs,
            "dimensions": self.dims,
        }

        for attempt in range(1, self._max_attempts + 1):
            self.requests += 1

            try:
                response = await self._client.post("/embeddings", json=body)
            except httpx.TransportError as exc:
                problem = f"network: {type(exc).__name__}"
                status = None
                wait = 0.0
            else:
                if response.status_code == 200:
                    data = sorted(
                        response.json()["data"],
                        key=lambda item: item.get("index", 0),
                    )
                    return [item["embedding"] for item in data]

                status = response.status_code
                problem = f"HTTP {status}: {response.text[:200]}"

                try:
                    wait = float(response.headers.get("retry-after") or 0)
                except ValueError:
                    wait = 0.0

            if attempt == self._max_attempts or (status is not None and status not in RETRYABLE):
                raise EmbeddingError(problem, status)

            await self._sleep(min(30.0, wait or 2.0**attempt))

        raise EmbeddingError("unreachable")  # pragma: no cover

    async def embed(
        self,
        texts: list[str],
        *,
        query: bool = False,
        task_type: str | None = None,
    ) -> list[list[float]]:
        if task_type is not None:
            if task_type not in {"document", "query"}:
                raise ValueError("task_type must be 'document' or 'query'")
            query = task_type == "query"

        prepared = [self._prepare(text, query) for text in texts]
        vectors: list[list[float]] = []

        while len(vectors) < len(prepared):
            group = prepared[len(vectors) : len(vectors) + self.batch]

            try:
                found = await self._post(group)
            except EmbeddingError as error:
                if error.status == 400 and self.batch > 1:
                    self.batch = 1
                    continue
                raise

            if len(found) != len(group):
                if self.batch > 1:
                    self.batch = 1
                    continue
                raise EmbeddingError(f"asked for {len(group)} vectors, got {len(found)}")

            vectors += [fit(vector, self.dims) for vector in found]

        return vectors

    async def aclose(self) -> None:
        await self._client.aclose()


class LocalEmbedder:
    """A small open model on your CPU: no API key and no quota."""

    def __init__(self, name: str, dims: int | None = None) -> None:
        from fastembed import TextEmbedding

        self._engine = TextEmbedding(model_name=name)
        self.model = f"local:{name}"
        self.dims = dims or len(next(iter(self._engine.embed(["size"]))))

    async def embed(
        self,
        texts: list[str],
        *,
        query: bool = False,
    ) -> list[list[float]]:
        run = self._engine.query_embed if query else self._engine.embed
        found = await asyncio.to_thread(lambda: [vector.tolist() for vector in run(texts)])
        return [fit(vector, self.dims) for vector in found]


class FakeEmbedder:
    """Hash words into vector slots, making texts with shared words similar."""

    def __init__(self, model: str = "fake-embed", dims: int = 64) -> None:
        self.model = model
        self.dims = dims
        self.calls = 0
        self.texts: list[str] = []

    def one(self, text: str) -> list[float]:
        vector = [0.0] * self.dims

        for word in re.findall(r"[a-z0-9]+", text.lower()):
            slot = int.from_bytes(hashlib.blake2b(word.encode(), digest_size=4).digest())
            vector[slot % self.dims] += 1.0

        if any(vector):
            return fit(vector, self.dims)

        return [1.0] + [0.0] * (self.dims - 1)

    def embed_one(self, text: str) -> list[float]:
        """Embed one text directly, counting it as one fake call."""
        self.calls += 1
        self.texts.append(text)
        return self.one(text)

    async def embed(
        self,
        texts: list[str],
        *,
        query: bool = False,
    ) -> list[list[float]]:
        self.calls += 1
        self.texts += texts
        return [self.one(text) for text in texts]


def build_embedder(
    settings: Settings,
    model: str | None = None,
    dims: int | None = None,
) -> Embedder | None:
    """Build an embedder. Return None when an API key is not configured."""
    name = model or settings.embed_model

    if name.startswith("local:"):
        return LocalEmbedder(name.removeprefix("local:"), dims)

    key = settings.embed_api_key or settings.gemini_api_key
    if not key:
        return None

    size = dims or settings.embed_dims
    return ApiEmbedder(
        settings.embed_base_url,
        key,
        name,
        size,
        batch=settings.embed_batch,
    )


class TokenPace:
    """Limit the number of tokens sent per minute."""

    def __init__(
        self,
        per_minute: float,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if per_minute <= 0:
            raise ValueError("per_minute must be greater than zero")

        self._per_second = per_minute / 60
        self._clock = clock
        self._sleep = sleep
        self._next = 0.0

    async def wait(self, tokens: int) -> None:
        now = self._clock()
        delay = max(0.0, self._next - now)
        self._next = max(now, self._next) + tokens / self._per_second

        if delay:
            await self._sleep(delay)


async def missing(
    session: AsyncSession,
    embedder: Embedder,
    strategy: str,
    document_id: int | None = None,
) -> list[tuple[str, str]]:
    """Return unique (sha256, text) pairs not yet cached for this model and size."""
    cached = select(EmbeddingCache.sha256).where(
        EmbeddingCache.model == embedder.model,
        EmbeddingCache.dims == embedder.dims,
    )

    stmt = (
        select(Chunk.sha256, func.min(Chunk.text))
        .where(
            Chunk.strategy == strategy,
            Chunk.kind != "parent",
            Chunk.sha256.not_in(cached),
        )
        .group_by(Chunk.sha256)
        .order_by(func.min(Chunk.id))
    )

    if document_id is not None:
        stmt = stmt.where(Chunk.document_id == document_id)

    return [(sha, text) for sha, text in await session.execute(stmt)]


async def embed_chunks(
    session: AsyncSession,
    embedder: Embedder,
    strategy: str,
    *,
    batch: int = 16,
    pace: TokenPace | None = None,
    limit: int = 0,
    document_id: int | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> dict[str, int]:
    """Embed uncached texts in batches, saving each completed batch."""
    if batch < 1:
        raise ValueError("batch must be at least 1")

    todo = await missing(session, embedder, strategy, document_id)
    todo = todo[:limit] if limit else todo

    counts = {
        "embedded": 0,
        "tokens": 0,
        "batches": 0,
    }

    for start in range(0, len(todo), batch):
        group = todo[start : start + batch]
        size = sum(max(1, len(text) // 4) for _, text in group)

        if pace:
            await pace.wait(size)

        vectors = await embedder.embed([text for _, text in group])

        rows = [
            {
                "sha256": sha,
                "model": embedder.model,
                "dims": embedder.dims,
                "vector": vector,
            }
            for (sha, _), vector in zip(group, vectors, strict=True)
        ]

        await session.execute(insert(EmbeddingCache).values(rows).on_conflict_do_nothing())
        await session.commit()

        counts["embedded"] += len(group)
        counts["tokens"] += size
        counts["batches"] += 1

        if progress:
            progress(counts["embedded"], len(todo))

    return counts


async def cache_counts(
    session: AsyncSession,
    embedder: Embedder,
    strategy: str,
) -> dict[str, int]:
    """Count distinct chunk texts, cached texts, and texts still missing."""
    texts = await session.scalar(
        select(func.count(func.distinct(Chunk.sha256))).where(
            Chunk.strategy == strategy,
            Chunk.kind != "parent",
        )
    )

    total = texts or 0
    todo = len(await missing(session, embedder, strategy))

    return {
        "texts": total,
        "cached": total - todo,
        "missing": todo,
    }
