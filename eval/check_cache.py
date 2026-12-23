import asyncio

from flyright.config import get_settings
from flyright.db.session import make_engine, make_sessionmaker
from flyright.ingest.embed import build_embedder, cache_counts


async def main():
    settings = get_settings()
    embedder = build_embedder(settings)

    if embedder is None:
        print("Gemini API key not configured")
        return

    engine = make_engine(settings)

    try:
        async with make_sessionmaker(engine)() as session:
            counts = await cache_counts(
                session,
                embedder,
                settings.chunk_strategy,
            )
            print(f"Total texts: {counts['texts']}")
            print(f"Cached vectors: {counts['cached']}")
            print(f"Remaining: {counts['missing']}")
    finally:
        await engine.dispose()
        if hasattr(embedder, "aclose"):
            await embedder.aclose()


if __name__ == "__main__":
    asyncio.run(main())
