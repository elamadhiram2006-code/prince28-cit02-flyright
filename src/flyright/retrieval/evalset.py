"""Helpers for loading and scoring retrieval evaluation cases."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Case:
    question: str
    expect: list[dict[str, Any]]

    @property
    def answerable(self) -> bool:
        return bool(self.expect)


def load_cases(path: str | Path) -> list[Case]:
    """Load evaluation cases from JSONL, ignoring blank and TODO questions."""
    cases: list[Case] = []

    with Path(path).open("r", encoding="utf-8-sig") as file:
        for line_number, line in enumerate(file, start=1):
            if not line.strip():
                continue

            try:
                item = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSON on line {line_number}: {exc.msg}") from exc

            question = str(item.get("q", item.get("question", ""))).strip()
            if not question or question.casefold() == "todo: write a question":
                continue

            expectations = item.get("expect", [])
            if expectations is None:
                expectations = []
            if not isinstance(expectations, list):
                raise ValueError(f"Invalid expect value on line {line_number}: expected a list")

            cases.append(Case(question, expectations))

    return cases


def _normalise(value: Any) -> str:
    text = str(value or "").casefold()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    words = []

    for word in text.split():
        if len(word) > 4 and word.endswith("ies"):
            word = word[:-3] + "y"
        elif len(word) > 4 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        words.append(word)

    return " ".join(words)


def _result_values(result: Mapping[str, Any]) -> list[str]:
    values: list[str] = []

    for key in ("document", "doc", "title", "url", "path", "source", "slug"):
        value = result.get(key)

        if isinstance(value, Mapping):
            values.extend(
                str(value.get(nested_key, ""))
                for nested_key in ("title", "name", "url", "path", "slug")
            )
        elif value is not None:
            values.append(str(value))

    return values


def _document_matches(expected: Any, result: Mapping[str, Any]) -> bool:
    target = _normalise(expected)
    if not target:
        return False

    expected_words = target.split()
    candidates = [
        _normalise(value).split() for value in _result_values(result) if _normalise(value)
    ]

    for candidate_words in candidates:
        # Every expected word must match a candidate word. Prefix matching
        # handles common variants such as "param" and "parameter".
        if all(
            any(
                candidate == word
                or (
                    len(word) >= 4
                    and len(candidate) >= 4
                    and (candidate.startswith(word) or word.startswith(candidate))
                )
                for candidate in candidate_words
            )
            for word in expected_words
        ):
            return True

    return False


def _matches_expectation(
    expectation: Mapping[str, Any],
    result: Mapping[str, Any],
) -> bool:
    if not expectation:
        return False

    expected_doc = expectation.get("doc", expectation.get("document"))
    if not expected_doc or not _document_matches(expected_doc, result):
        return False

    expected_page = expectation.get("page")
    if expected_page is None:
        return True

    try:
        page = int(expected_page)
        page_start = int(result.get("page_no", result.get("page", 0)))
        page_end = int(result.get("page_end", page_start))
    except (TypeError, ValueError):
        return False

    return page_start <= page <= page_end


def matches(
    expectation: Case | Mapping[str, Any],
    result: Mapping[str, Any],
) -> bool:
    """Return whether a result satisfies a case or one expected document/page."""
    if isinstance(expectation, Case):
        return any(_matches_expectation(item, result) for item in expectation.expect)

    return _matches_expectation(expectation, result)


def first_hit(case: Case, results: Sequence[Mapping[str, Any]]) -> int | None:
    """Return the 1-based rank of the first result matching a case."""
    for rank, result in enumerate(results, start=1):
        if matches(case, result):
            return rank
    return None


def summarise(ranks: Sequence[int | None], k: int = 5) -> dict[str, float]:
    """Calculate hit rate at k and mean reciprocal rank across all hits."""
    if not ranks:
        return {"hit": 0.0, "mrr": 0.0}

    hits = [rank for rank in ranks if rank is not None and 1 <= rank <= k]
    reciprocal_ranks = [1 / rank for rank in ranks if rank is not None and rank > 0]

    hit_rate = len(hits) / len(ranks)
    mrr = sum(reciprocal_ranks) / len(ranks)

    return {
        "hit": round(hit_rate, 3),
        "mrr": round(mrr, 3),
    }
