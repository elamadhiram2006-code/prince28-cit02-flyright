import asyncio

from sqlalchemy import text

from flyright.config import get_settings
from flyright.db.session import make_engine


async def main():
    engine = make_engine(get_settings())

    async with engine.connect() as conn:
        result = await conn.execute(
            text("""
                SELECT
                    COUNT(*) AS total_chunks,
                    COUNT(embedding) AS indexed_chunks
                FROM chunks
            """)
        )

        row = result.one()

        print(f"Total chunks: {row.total_chunks}")
        print(f"Indexed vectors: {row.indexed_chunks}")

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
