"""Estimate vector capacity for the full FlyRight corpus."""

import argparse
import asyncio
from pathlib import Path

from sqlalchemy import func, select

from flyright.config import get_settings
from flyright.db.models import Chunk, Page
from flyright.db.session import make_engine, make_sessionmaker

PRICE_USD_PER_MILLION_TOKENS = 0.15
INR_PER_USD = 95
BYTES_PER_DIMENSION = 4
MIB = 1024 * 1024

START_MARKER = "<!-- vectors:start -->"
END_MARKER = "<!-- vectors:end -->"


def mib(value: float) -> float:
    return value / MIB


async def measure(full_pages: int, strategy: str | None) -> str:
    settings = get_settings()
    strategy = strategy or settings.chunk_strategy

    engine = make_engine(settings)

    try:
        async with make_sessionmaker(engine)() as session:
            pages = await session.scalar(select(func.count(Page.id))) or 0

            chunk_query = (
                select(
                    Chunk.sha256.label("sha256"),
                    func.max(Chunk.tokens).label("tokens"),
                )
                .where(
                    Chunk.strategy == strategy,
                    Chunk.kind != "parent",
                )
                .group_by(Chunk.sha256)
                .subquery()
            )

            unique_chunks = await session.scalar(select(func.count()).select_from(chunk_query)) or 0

            unique_tokens = (
                await session.scalar(select(func.coalesce(func.sum(chunk_query.c.tokens), 0))) or 0
            )

            total_chunks = (
                await session.scalar(
                    select(func.count(Chunk.id)).where(
                        Chunk.strategy == strategy,
                        Chunk.kind != "parent",
                    )
                )
                or 0
            )

    finally:
        await engine.dispose()

    if pages == 0:
        raise RuntimeError("No pages found in the database.")

    scale = full_pages / pages
    projected_chunks = round(unique_chunks * scale)
    projected_tokens = round(unique_tokens * scale)
    projected_total_chunks = round(total_chunks * scale)

    dimensions = [
        ("Configured model", settings.embed_dims),
        ("3072 dimensions", 3072),
        ("256 dimensions", 256),
    ]

    lines = [
        "## Vector capacity estimate",
        "",
        "**Measurement date:** 2026-12-01",
        f"**Chunk strategy:** `{strategy}`",
        f"**Full corpus target:** {full_pages:,} pages",
        "",
        "| Metric | Measured / estimated value |",
        "|---|---:|",
        f"| Current pages | {pages:,} |",
        f"| Current chunks | {total_chunks:,} |",
        f"| Current unique chunk texts | {unique_chunks:,} |",
        f"| Current unique chunk tokens | {unique_tokens:,} |",
        f"| Scale factor | {scale:.3f}x |",
        f"| Projected chunks | {projected_total_chunks:,} |",
        f"| Projected unique vectors | {projected_chunks:,} |",
        f"| Projected tokens | {projected_tokens:,} |",
        "",
        "### Vector storage estimates",
        "",
        "Each vector dimension is estimated at 4 bytes. Index storage is",
        "estimated at approximately the same size as the raw vector payload.",
        "",
        "| Model dimensions | Raw vectors | Index estimate | Combined estimate |",
        "|---:|---:|---:|---:|",
    ]

    for label, dims in dimensions:
        raw = projected_chunks * dims * BYTES_PER_DIMENSION
        index = raw
        lines.append(
            f"| {label} ({dims:,}) | {mib(raw):.2f} MiB "
            f"| {mib(index):.2f} MiB | {mib(raw + index):.2f} MiB |"
        )

    cost_usd = projected_tokens * PRICE_USD_PER_MILLION_TOKENS / 1_000_000
    cost_inr = cost_usd * INR_PER_USD

    lines.extend(
        [
            "",
            "### One-time embedding cost",
            "",
            f"- Assumed price: ${PRICE_USD_PER_MILLION_TOKENS:.2f} per million tokens.",
            f"- Assumed exchange rate: Rs {INR_PER_USD} per US dollar.",
            f"- Estimated cost: ${cost_usd:.4f} (approximately Rs {cost_inr:.2f}).",
            "",
            "### Notes",
            "",
            "- Estimates scale the measured corpus by the target-to-current page ratio.",
            "- Vector estimates exclude PostgreSQL row and table overhead.",
            "- Index size is an approximate planning allowance, not a measured index.",
            "- Actual costs depend on the selected embedding provider and its pricing.",
            "- The configured model dimensions come from the project settings.",
        ]
    )

    return "\n".join(lines)


def update_capacity_file(report: str) -> None:
    path = Path("docs/CAPACITY.md")
    content = path.read_text(encoding="utf-8") if path.exists() else ""

    if START_MARKER in content and END_MARKER in content:
        before, remainder = content.split(START_MARKER, 1)
        _, after = remainder.split(END_MARKER, 1)
        content = before + START_MARKER + "\n\n" + report + "\n\n" + END_MARKER + after
    else:
        content = (
            content.rstrip() + "\n\n" + START_MARKER + "\n\n" + report + "\n\n" + END_MARKER + "\n"
        )

    path.write_text(content, encoding="utf-8")


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full-pages", type=int, default=1200)
    parser.add_argument("--strategy")
    args = parser.parse_args()

    if args.full_pages <= 0:
        parser.error("--full-pages must be greater than zero")

    report = await measure(args.full_pages, args.strategy)
    update_capacity_file(report)
    print(report)
    print("\nUpdated docs/CAPACITY.md")


if __name__ == "__main__":
    asyncio.run(main())
