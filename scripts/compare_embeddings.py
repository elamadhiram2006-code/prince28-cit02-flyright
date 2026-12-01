"""Compare embedding models using exact cosine similarity and retrieval metrics."""

import argparse
import asyncio
import sys
import time

from sqlalchemy import and_, select

from flyright.config import get_settings
from flyright.db.models import Chunk, Document, EmbeddingCache
from flyright.db.session import make_engine, make_sessionmaker
from flyright.ingest.embed import (
    EmbeddingError,
    TokenPace,
    build_embedder,
    cache_counts,
    cosine,
    embed_chunks,
)
from flyright.retrieval.evalset import first_hit, load_cases, summarise


def parse_model(value: str) -> tuple[str, int | None]:
    if "@" not in value:
        return value, None
    model, dimensions = value.rsplit("@", 1)
    return model, int(dimensions)


async def compare_model(args, settings, engine, cases):
    model, dims = parse_model(args.model)
    embedder = build_embedder(settings, model, dims)

    if embedder is None:
        raise RuntimeError("No embedding API key configured.")

    started = time.perf_counter()
    strategy = args.strategy or settings.chunk_strategy

    try:
        async with make_sessionmaker(engine)() as session:
            before = await cache_counts(session, embedder, strategy)
            print(
                f"\n{embedder.model} ({embedder.dims} dimensions): "
                f"{before['cached']}/{before['texts']} cached; "
                f"{before['missing']} remaining"
            )

            if before["missing"]:

                def progress(done, total):
                    print(f"  Embedded {done}/{total}", flush=True)

                await embed_chunks(
                    session,
                    embedder,
                    strategy,
                    batch=settings.embed_batch,
                    pace=TokenPace(settings.embed_tpm),
                    progress=progress,
                )

            stmt = (
                select(
                    Chunk.id,
                    Chunk.sha256,
                    Chunk.text,
                    Chunk.page_no,
                    Chunk.page_end,
                    Document.title,
                    EmbeddingCache.vector,
                )
                .join(Document, Document.id == Chunk.document_id)
                .join(
                    EmbeddingCache,
                    and_(
                        EmbeddingCache.sha256 == Chunk.sha256,
                        EmbeddingCache.model == embedder.model,
                        EmbeddingCache.dims == embedder.dims,
                    ),
                )
                .where(
                    Chunk.strategy == strategy,
                    Chunk.kind != "parent",
                )
                .order_by(Chunk.id)
            )
            rows = (await session.execute(stmt)).all()

            if not rows:
                raise RuntimeError("No embedded chunks found for this model.")

            questions = [case.question for case in cases]
            query_vectors = await embedder.embed(questions, query=True)

            answerable_ranks = []
            best_scores = []
            unanswerable_scores = []

            for case, query_vector in zip(cases, query_vectors, strict=True):
                ranked = sorted(
                    (
                        {
                            "id": row.id,
                            "document": row.title,
                            "page_no": row.page_no,
                            "page_end": row.page_end,
                            "text": row.text,
                            "score": cosine(query_vector, row.vector),
                        }
                        for row in rows
                    ),
                    key=lambda item: item["score"],
                    reverse=True,
                )

                rank = first_hit(case, ranked)
                best_scores.append(ranked[0]["score"])

                if case.answerable:
                    answerable_ranks.append(rank)
                else:
                    unanswerable_scores.append(ranked[0]["score"])

                if args.show:
                    print(f"\nQ: {case.question}")
                    print(f"Best score: {ranked[0]['score']:.4f}")
                    print(f"Relevant result rank: {rank or 'not found'}")
                    for index, item in enumerate(ranked[:5], start=1):
                        print(
                            f"  {index}. score={item['score']:.4f} "
                            f"| {item['document']} "
                            f"| pages {item['page_no']}-{item['page_end']}"
                        )
                        print(f"     {item['text'][:250].replace(chr(10), ' ')}")

            metrics = summarise(answerable_ranks)
            lowest_answerable = min(
                score for case, score in zip(cases, best_scores, strict=True) if case.answerable
            )

            print(f"\nRESULT: {embedder.model} ({embedder.dims} dims)")
            print(f"Answerable questions: {len(answerable_ranks)}")
            print(f"Hit@5: {metrics['hit']:.3f}")
            print(f"MRR: {metrics['mrr']:.3f}")
            print(f"Lowest best score among answerable questions: {lowest_answerable:.4f}")

            if unanswerable_scores:
                print(
                    "Highest best score among unanswerable questions: "
                    f"{max(unanswerable_scores):.4f}"
                )

            print(f"Chunks ranked: {len(rows)}")
            print(f"Elapsed: {time.perf_counter() - started:.1f}s")

            return {
                "model": embedder.model,
                "dims": embedder.dims,
                "hit": metrics["hit"],
                "mrr": metrics["mrr"],
            }
    finally:
        if hasattr(embedder, "aclose"):
            await embedder.aclose()


async def main_async(args):
    settings = get_settings()
    cases = load_cases(args.eval)
    engine = make_engine(settings)
    results = []

    try:
        for value in args.models:
            args.model = value
            try:
                result = await compare_model(args, settings, engine, cases)
                results.append(result)
            except EmbeddingError as error:
                print(f"\nFAILED {value}: {error}")
                print("Completed embedding batches remain cached; rerun to resume.")
            except Exception as error:
                print(f"\nFAILED {value}: {type(error).__name__}: {error}")
    finally:
        await engine.dispose()

    if results:
        print("\nMODEL COMPARISON")
        print(f"{'Model':42} {'Dims':>6} {'Hit@5':>8} {'MRR':>8}")
        for result in results:
            print(
                f"{result['model']:42} {result['dims']:>6} "
                f"{result['hit']:>8.3f} {result['mrr']:>8.3f}"
            )

    return 0 if results else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "models",
        nargs="+",
        help="Models, e.g. gemini-embedding-001 gemini-embedding-2 gemini-embedding-001@256",
    )
    parser.add_argument("--show", action="store_true", help="Show top five chunks per question")
    parser.add_argument("--eval", default="eval/retrieval_set.jsonl")
    parser.add_argument("--strategy", help="Chunk strategy; defaults to configured strategy")
    return asyncio.run(main_async(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
