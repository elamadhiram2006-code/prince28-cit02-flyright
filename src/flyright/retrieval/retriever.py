"""Embed search questions and retrieve matching chunks."""

from flyright.config import Settings
from flyright.ingest.embed import Embedder
from flyright.retrieval.vector import Hit, vector_search

MAX_REMEMBERED = 256


class Retriever:
    """Turn questions into vectors and search the chunk database."""

    def __init__(
        self,
        session,
        embedder: Embedder,
        settings: Settings,
        memory: dict,
    ):
        self.session = session
        self.embedder = embedder
        self.settings = settings
        self.memory = memory

    async def embed_query(self, query: str) -> list[float]:
        """Embed a question, remembering recently used query vectors."""
        key = (
            self.embedder.model,
            self.embedder.dims,
            " ".join(query.lower().split()),
        )

        if key not in self.memory:
            if len(self.memory) >= MAX_REMEMBERED:
                self.memory.pop(next(iter(self.memory)))

            vectors = await self.embedder.embed([query], query=True)
            self.memory[key] = vectors[0]

        return self.memory[key]

    async def search(
        self,
        query: str,
        *,
        k: int = 5,
        filters: dict | None = None,
    ) -> list[Hit]:
        """Embed the question and return the nearest matching chunks."""
        vector = await self.embed_query(query)

        return await vector_search(
            self.session,
            vector,
            strategy=self.settings.chunk_strategy,
            k=k,
            filters=filters,
        )
