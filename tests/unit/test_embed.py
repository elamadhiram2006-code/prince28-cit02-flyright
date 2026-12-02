import json

import httpx
import pytest

from flyright.config import Settings
from flyright.ingest.embed import (
    ApiEmbedder,
    EmbeddingError,
    FakeEmbedder,
    TokenPace,
    build_embedder,
    cosine,
    fit,
)
from flyright.retrieval.evalset import (
    Case,
    first_hit,
    load_cases,
    matches,
    summarise,
)


def server(handler):
    requests = []

    def record(request):
        body = json.loads(request.content)
        requests.append(body)
        return handler(request, body)

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(record),
        base_url="https://e.test",
    )
    return client, requests


def vectors(body, length=8):
    return {
        "data": [
            {
                "index": i,
                "embedding": [float(len(text))] + [1.0] * (length - 1),
            }
            for i, text in reversed(list(enumerate(body["input"])))
        ]
    }


async def no_sleep(seconds):
    return None


def test_fit_and_cosine():
    vector = fit([3, 4, 100, 100], 2)
    assert vector == pytest.approx([0.6, 0.8])
    assert cosine(vector, vector) == pytest.approx(1.0)

    with pytest.raises(EmbeddingError, match="EMBED_DIMS wants 8"):
        fit([1, 2], 8)


@pytest.mark.asyncio
async def test_api_batches_and_orders_results():
    def handler(request, body):
        return httpx.Response(200, json=vectors(body, 4))

    client, requests = server(handler)
    embedder = ApiEmbedder(
        model="test-model",
        dims=4,
        api_key="",
        base_url="https://e.test",
        batch=2,
        client=client,
        sleep=no_sleep,
    )

    result = await embedder.embed(["a", "bb", "ccc", "dddd", "eeeee"])

    assert [len(item["input"]) for item in requests] == [2, 2, 1]
    assert all(item["model"] == "test-model" for item in requests)
    assert len(result) == 5
    assert all(len(vector) == 4 for vector in result)
    assert [vector[0] for vector in result] == sorted(vector[0] for vector in result)
    await embedder.aclose()


@pytest.mark.asyncio
async def test_api_retries_429_and_stops_on_401():
    waits = []
    attempts = 0

    async def sleep(seconds):
        waits.append(seconds)

    def handler(request, body):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(
                429,
                headers={"Retry-After": "7"},
                json={"error": "rate limited"},
            )
        return httpx.Response(200, json=vectors(body, 4))

    client, requests = server(handler)
    embedder = ApiEmbedder(
        model="test-model",
        dims=4,
        api_key="",
        base_url="https://e.test",
        client=client,
        sleep=sleep,
    )

    await embedder.embed(["hello"])
    assert waits == [7.0]
    assert len(requests) == 2
    await embedder.aclose()

    client, _ = server(lambda request, body: httpx.Response(401, json={"error": "unauthorized"}))
    embedder = ApiEmbedder(
        model="test-model",
        dims=4,
        api_key="",
        base_url="https://e.test",
        client=client,
        sleep=no_sleep,
    )

    with pytest.raises(EmbeddingError, match="401"):
        await embedder.embed(["hello"])
    await embedder.aclose()


@pytest.mark.asyncio
async def test_api_falls_back_to_single_input():
    calls = []

    def handler(request, body):
        calls.append(body)
        if len(body["input"]) > 1:
            return httpx.Response(400, json={"error": "one input only"})
        return httpx.Response(200, json=vectors(body, 4))

    client, _ = server(handler)
    embedder = ApiEmbedder(
        model="test-model",
        dims=4,
        api_key="",
        base_url="https://e.test",
        batch=8,
        client=client,
        sleep=no_sleep,
    )

    result = await embedder.embed(["a", "bb", "ccc"])
    assert len(result) == 3
    assert [len(call["input"]) for call in calls] == [3, 1, 1, 1]
    await embedder.aclose()

    calls = []

    def incomplete_handler(request, body):
        calls.append(body)
        data = vectors(body, 4)["data"][:1]
        return httpx.Response(200, json={"data": data})

    client, _ = server(incomplete_handler)
    embedder = ApiEmbedder(
        model="test-model",
        dims=4,
        api_key="",
        base_url="https://e.test",
        batch=8,
        client=client,
        sleep=no_sleep,
    )

    result = await embedder.embed(["a", "bb", "ccc"])
    assert len(result) == 3
    assert len(calls) == 4
    await embedder.aclose()


@pytest.mark.asyncio
async def test_gemini_embedding_2_prefixes():
    captured = []

    def handler(request, body):
        captured.append(body)
        return httpx.Response(200, json=vectors(body, 4))

    client, _ = server(handler)
    embedder = ApiEmbedder(
        model="gemini-embedding-2",
        dims=4,
        api_key="",
        base_url="https://e.test",
        client=client,
        sleep=no_sleep,
    )

    await embedder.embed(
        ["Path parameters are declared in the path."],
        task_type="document",
    )
    await embedder.embed(
        ["how to declare a path parameter"],
        task_type="query",
    )

    assert captured[0]["input"] == ["title: none | text: Path parameters are declared in the path."]
    assert captured[1]["input"] == ["task: search result | query: how to declare a path parameter"]
    await embedder.aclose()


def test_fake_embedder_similarity():
    embedder = FakeEmbedder(dims=64)
    first = embedder.embed_one("path parameters are declared in a path")
    similar = embedder.embed_one("path parameters are declared in the path")
    unrelated = embedder.embed_one("chocolate cake recipe with vanilla")

    assert cosine(first, similar) > 0.5
    assert cosine(first, unrelated) < 0.5
    assert embedder.calls == 3
    assert len(first) == 64


@pytest.mark.asyncio
async def test_token_pace():
    clock = [0.0]
    waits = []

    async def sleep(seconds):
        waits.append(seconds)
        clock[0] += seconds

    pace = TokenPace(
        per_minute=6000,
        clock=lambda: clock[0],
        sleep=sleep,
    )

    await pace.wait(500)
    await pace.wait(500)
    await pace.wait(100)

    assert waits == [5.0, 5.0]


def test_build_embedder():
    settings = Settings(
        app_env="ci",
        database_url="postgresql://localhost:5432/unused",
        embed_api_key="",
        gemini_api_key="",
        _env_file=None,
    )
    assert build_embedder(settings) is None

    settings = Settings(
        app_env="ci",
        database_url="postgresql://localhost:5432/unused",
        embed_api_key="test-key",  # pragma: allowlist secret
        embed_model="gemini-embedding-2",
        embed_dims=256,
        embed_batch=16,
        _env_file=None,
    )

    embedder = build_embedder(settings)

    assert isinstance(embedder, ApiEmbedder)
    assert embedder.model == "gemini-embedding-2"
    assert embedder.dims == 256
    assert embedder.batch == 16


def test_load_cases(tmp_path):
    path = tmp_path / "cases.jsonl"
    path.write_text(
        "\n".join(
            [
                json.dumps({"q": "find path parameters", "expect": [{"doc": "path params"}]}),
                "",
                json.dumps({"q": "TODO: write a question", "expect": []}),
                json.dumps({"q": "unanswerable question", "expect": []}),
            ]
        ),
        encoding="utf-8",
    )

    cases = load_cases(path)
    assert len(cases) == 2
    assert cases[0].answerable is True
    assert cases[1].answerable is False

    path.write_text(
        '{"q": "valid"}\nnot valid json\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="line 2"):
        load_cases(path)


def test_matches_and_first_hit():
    case = Case(
        "find path parameters",
        [{"doc": "path param", "page": 2}],
    )

    results = [
        {"document": "Other Document", "page_no": 2},
        {"document": "Path Parameters", "page_no": 1},
        {
            "document": "Path Parameters",
            "page_no": 2,
            "page_end": 3,
        },
    ]

    assert matches(case, results[1]) is False
    assert matches(case, results[2]) is True
    assert first_hit(case, results) == 3

    assert first_hit(case, [{"document": "unrelated"}]) is None
    assert matches(Case("question", [{}]), results[2]) is False


def test_summarise():
    result = summarise([1, 2, None, 6], k=5)

    assert result["hit"] == 0.5
    assert result["mrr"] == round((1 + 0.5 + 1 / 6) / 4, 3)

    empty = summarise([], k=5)
    assert empty["hit"] == 0
    assert empty["mrr"] == 0
