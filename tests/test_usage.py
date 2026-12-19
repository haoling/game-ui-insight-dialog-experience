# pyright: basic
"""モデル呼び出しの使用量を係ごとに数える。"""

import contextlib

import httpx

from guide.head.client import HeadError, OpenAICompatHead
from guide.usage import UsageMeter


def test_meter_sums_cost_per_role_and_model() -> None:
    t = [0.0]
    m = UsageMeter(clock=lambda: t[0])
    events = []
    m.listener = events.append
    m.record(
        "observer", "vlm", {"cost": 0.002, "prompt_tokens": 1000, "completion_tokens": 50}, 900
    )
    t[0] = 4000.0
    m.record("observer", "vlm", {"cost": 0.003}, 1100)
    m.record("head", "llm", {}, 500)  # 費用を返さないAPI
    m.record("system", "small", None, 30000, error=True)
    by = {(u["role"], u["model"]): u for u in m.snapshot()}
    obs = by[("observer", "vlm")]
    assert obs["label"] == "観察係" and obs["calls"] == 2
    assert obs["cost_total"] == 0.005 and obs["cost_last_hour"] == 0.003
    assert obs["tokens_in"] == 1000 and obs["avg_latency_ms"] == 1000
    assert by[("head", "llm")]["cost_unknown_calls"] == 1
    assert by[("system", "small")]["errors"] == 1
    assert events[-1]["kind"] == "usage"


async def test_openai_compat_head_records_every_call() -> None:
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 2:
            return httpx.Response(500, text="boom")
        return httpx.Response(
            200,
            json={
                "model": "m",
                "choices": [{"message": {"content": "{}"}}],
                "usage": {"cost": 0.01, "prompt_tokens": 3, "completion_tokens": 4},
            },
        )

    meter = UsageMeter()
    head = OpenAICompatHead(
        base_url="http://x",
        api_key=None,
        model="m",
        role="observer",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        meter=meter,
    )
    await head.ask([{"role": "user", "content": "hi"}])
    with contextlib.suppress(HeadError):
        await head.ask([{"role": "user", "content": "hi"}])
    (line,) = meter.snapshot()
    assert line["calls"] == 2 and line["errors"] == 1 and line["cost_total"] == 0.01
