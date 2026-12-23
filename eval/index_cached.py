import asyncio

from flyright.config import get_settings
from flyright.db.session import make_engine, make_sessionmaker
from flyright.retrieval.vector import index_embeddings


async def main():
    settings = get_settings()
    engine = make_engine(settings)

    try:
        async with make_sessionmaker(engine)() as session:
            indexed = await index_embeddings(
                session,
                settings.embed_model,
                settings.embed_dims,
                settings.chunk_strategy,
            )

            print(f"Newly indexed vectors: {indexed}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
