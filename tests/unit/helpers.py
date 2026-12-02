"""Helpers shared by retrieval tests."""

from flyright.retrieval.vector import Hit


def hit(n: int, text: str, **changes) -> Hit:
    """Build a sample retrieval hit."""
    base = {
        "chunk_id": n,
        "document_id": n,
        "document": f"Guide {n}",
        "url": f"https://x.test/guide-{n}",
        "page_no": n,
        "page_end": n,
        "headings": ["Guide", f"Part {n}"],
        "kind": "text",
        "text": text,
        "score": round(0.9 - n / 10, 2),
        "metadata": {"year": 2024},
    }
    return Hit(**(base | changes))
