# pyright: basic
import json

import httpx
import pytest

from guide.head import FakeHead, OpenAICompatHead, head_from_env
from guide.head.client import HeadError


async def test_openai_compat_posts_schema_and_reads_reply() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(
            200,
            json={
                "model": "vendor/model-x",
                "choices": [{"message": {"content": '{"speak": true, "message": "はい"}'}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 3},
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    head = OpenAICompatHead(
        base_url="https://example.test/v1/", api_key="k", model="m", client=client
    )
    c = await head.complete([{"role": "user", "content": "やあ"}])
    assert c.text == '{"speak": true, "message": "はい"}'
    assert c.model == "vendor/model-x"
    assert c.usage["prompt_tokens"] == 10
    req = seen[0]
    assert str(req.url) == "https://example.test/v1/chat/completions"
    assert req.headers["authorization"] == "Bearer k"
    body = json.loads(req.content)
    assert body["model"] == "m"
    assert body["response_format"]["type"] == "json_schema"


async def test_openai_compat_without_structured_output() -> None:
    bodies: list[dict[str, object]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(req.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    head = OpenAICompatHead(
        base_url="http://x", api_key=None, model="m", structured=False, client=client
    )
    await head.complete([])
    assert "response_format" not in bodies[0]


async def test_openai_compat_http_error() -> None:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(401, text="no key"))
    )
    head = OpenAICompatHead(base_url="http://x", api_key=None, model="m", client=client)
    with pytest.raises(HeadError, match="401"):
        await head.complete([])


def test_head_from_env() -> None:
    head, repair = head_from_env({})
    assert isinstance(head, FakeHead)
    assert repair is None

    head, repair = head_from_env(
        {"GUIDE_HEAD": "openai", "GUIDE_HEAD_MODEL": "m", "GUIDE_SYSTEM_MODEL": "s"}
    )
    assert isinstance(head, OpenAICompatHead)
    assert head.model == "m"
    assert repair is not None

    with pytest.raises(ValueError, match="GUIDE_HEAD_MODEL"):
        head_from_env({"GUIDE_HEAD": "openai"})
    with pytest.raises(ValueError, match="fake or openai"):
        head_from_env({"GUIDE_HEAD": "nope"})


async def test_fake_head_scripted_then_default() -> None:
    head = FakeHead(replies=["壊れた"])
    first = await head.complete([{"role": "user", "content": "x"}])
    assert first.text == "壊れた"
    second = await head.complete([{"role": "user", "content": "プレイヤーに話しかけられた: やあ"}])
    assert json.loads(second.text)["message"] == "「やあ」って言ったね。"


async def test_openai_compat_retries_once_when_the_connection_was_dropped() -> None:
    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ReadError("", request=req)
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    head = OpenAICompatHead(base_url="http://x", api_key=None, model="m", client=client)
    assert (await head.complete([])).text == "{}"
    assert calls == 2
