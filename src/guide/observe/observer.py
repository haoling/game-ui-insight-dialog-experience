"""観察係: 手前のウィンドウの画像を VLM に見せ、何をしているかと何が変わったかを書かせる。

頭とは別の係。頭は観察の結果(文字)を状態ストアと出来事から読むだけで、画像は見ない。
予算(Budget)が足りないあいだに届いたフレームは1枚だけ待たせ、より大事なもの
(ウィンドウが変わった > 変化が大きい > 定期)が来たら入れ替える。小さい変化から間引かれる。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any, cast

import json_repair

from guide.observe.budget import Budget
from guide.observe.policy import Asker
from guide.protocol import Envelope

log = logging.getLogger("guide.observe")

OBSERVER_SOURCE = "observer@nerve"

OBSERVATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "activity": {"type": "string"},
        "game": {"type": ["string", "null"]},
        "playing": {"type": "boolean"},
        "summary": {"type": "string"},
        "notable": {"type": "boolean"},
        "details": {"type": "object"},
    },
    "required": ["activity", "game", "playing", "summary", "notable"],
    "additionalProperties": False,
}

OBSERVER_PROMPT = """\
あなたはゲームの相棒AIの「観察係」。プレイヤーのPCで一番手前にあるウィンドウの画像を見て、
いま何をしているかと、前の観察から何が変わったかを短く書く。話すのは別の係なので、ここでは書くだけ。

- 「前回」と書かれた画像があれば、それは前に見た同じウィンドウ。「今回」の画像と見比べて、
  何が変わったかを書く(通知やトーストが出た・消えた、ホットバーや持ち物が増えた・減った、
  体力が減った、場所や画面が変わった、など)。前回の画像が無いときだけ、初めて見る画面として書く
- 「変わった部分」と書かれた画像があれば、それは今回の画像のうち前回から変わったところの切り抜き
- タイトルにゲーム名があっても、攻略記事や動画を見ているだけのこともある。画像で確かめる
- 画面に書いてある文字(通知、トースト、メッセージ、数値)は読んで details に入れる
- 想像で埋めない。読めないものは読めないと書く

JSONで答える:
{"activity": "いま何をしているか(一文)",
 "game": "ゲーム名。ゲームでなければ null",
 "playing": ゲームを実際に操作している画面なら true(ランチャー、攻略記事、動画は false),
 "summary": "前の観察から変わったこと(一文。変わっていなければ「変化なし」)",
 "notable": 相棒が声をかける価値がある変化なら true
   (死亡、進捗や実績、新しいレシピ、珍しい入手、危険、失敗、困っていそう)。
   前回の画像にもすでに出ていた出来事(同じ死亡画面、同じ通知)は、もう伝えたので false
 "details": {読めた文字や数値}}
"""

_RANK = {"new_window": 3, "change": 2, "keyframe": 1}


def _priority(env: Envelope) -> tuple[int, float]:
    p = env.payload
    return _RANK.get(str(p.get("reason")), 0), float(p.get("score") or 0.0)


def frame_window_key(payload: dict[str, Any]) -> str:
    """screen.frame / screen.observed の payload から、目のウィンドウの key を取る。"""
    w = payload.get("window")
    if not isinstance(w, dict):
        return ""
    return str(cast(dict[str, Any], w).get("key", ""))


def parse_observation(text: str) -> dict[str, Any]:
    data: Any = json_repair.loads(text)
    if not isinstance(data, dict):
        raise ValueError(f"unexpected answer: {text[:200]}")
    d: dict[str, Any] = dict(data)  # pyright: ignore[reportUnknownArgumentType]
    game = d.get("game")
    details = d.get("details")
    return {
        "activity": str(d.get("activity") or ""),
        "game": str(game) if game else None,
        "playing": bool(d.get("playing", False)),
        "summary": str(d.get("summary") or ""),
        "notable": bool(d.get("notable", False)),
        "details": dict(details) if isinstance(details, dict) else {},  # pyright: ignore[reportUnknownArgumentType]
    }


_NO_NEWS = ("変化なし", "初回", "初めて", "最初の観察", "変わっていない")


def _is_news(summary: str) -> bool:
    """履歴に残す価値のある要約か(「変化なし」「初回観察」は残さない)。"""
    return bool(summary) and not any(w in summary for w in _NO_NEWS)


def _cost(usage: dict[str, Any]) -> float | None:
    c = usage.get("cost")
    return float(c) if isinstance(c, int | float) else None


class Observer:
    """1セッションに1人。フレームを受け取り(offer)、予算の範囲で VLM に見せる。

    結果は screen.observed の封筒にしてハブに publish する(JSONLに残り、セッションの受信箱に戻る)。
    """

    def __init__(
        self,
        model: Asker,
        budget: Budget,
        publish: Callable[[Envelope], Awaitable[Any]],
        *,
        history: int = 5,
        timeout: float = 45.0,
    ) -> None:
        self.model = model
        self.timeout = timeout
        """1回の呼び出しの上限(秒)。OpenRouter は待つあいだ空白を送り続けることがあり、
        HTTPの読み取りタイムアウトでは切れないので、呼び出し全体に上限をかける。"""
        self.budget = budget
        self._publish = publish
        self.pending: Envelope | None = None
        self.recent: deque[str] = deque(maxlen=history)
        self.activity: str | None = None
        self.dropped = 0
        self._task: asyncio.Task[None] | None = None
        self._window: str | None = None
        self.previous: str | None = None
        """前に見た同じウィンドウの画像(data URI)。今回と見比べさせる。"""
        self._closed = False

    def offer(self, env: Envelope) -> None:
        key = frame_window_key(env.payload)
        if key != self._window:
            # 別のウィンドウに変わった。前のウィンドウの待ちは捨て、様子は判定し直す
            self._window = key
            self.activity = None
            self.recent.clear()
            self.previous = None
            if self.pending is not None:
                self.dropped += 1
            self.pending = env
        elif self.pending is None or _priority(env) >= _priority(self.pending):
            if self.pending is not None:
                self.dropped += 1
            self.pending = env
        else:
            self.dropped += 1
        self._kick()

    def forget_window(self) -> None:
        """撮ってはいけないウィンドウに変わった。待っているフレームは見ずに捨てる。"""
        self._window = None
        self.pending = None
        self.activity = None
        self.recent.clear()
        self.previous = None

    def _kick(self) -> None:
        if self._closed or self.pending is None:
            return
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self._run(), name="observer")

    async def _run(self) -> None:
        try:
            wait = self.budget.wait()
            if wait > 0:
                await asyncio.sleep(min(wait, 3600.0))
            env, self.pending = self.pending, None
            if env is not None:
                await self._observe(env)
        finally:
            self._task = None
            self._kick()

    def messages(self, env: Envelope) -> list[dict[str, Any]]:
        """文字と画像を組にした chat messages(OpenAI互換の content parts)。"""
        p = env.payload
        parts: list[dict[str, Any]] = [{"type": "text", "text": self.text(env)}]
        shown = [("前回", self.previous), ("今回", str(p["image"]))]
        if p.get("crop"):
            shown.append(("変わった部分", str(p["crop"])))
        for label, url in shown:
            if url:
                parts.append({"type": "text", "text": f"{label}の画像:"})
                parts.append({"type": "image_url", "image_url": {"url": url}})
        return [
            {"role": "system", "content": OBSERVER_PROMPT},
            {"role": "user", "content": parts},
        ]

    def text(self, env: Envelope) -> str:
        p = env.payload
        w: dict[str, Any] = p.get("window") or {}
        lines = [
            f"ウィンドウ: {w.get('title', '')} ({w.get('process', '')})",
            f"送られた理由: {p.get('reason', '')}",
            f"前の観察での様子: {self.activity or 'まだ無い(このウィンドウを初めて見る)'}",
        ]
        if self.recent:
            lines.append("最近の変化(古い順):")
            lines += [f"- {s}" for s in self.recent]
        return "\n".join(lines)

    async def _observe(self, env: Envelope) -> None:
        p = env.payload
        started = time.monotonic()
        out: dict[str, Any] = {
            "frame_ref": p.get("frame_ref"),
            "reason": p.get("reason"),
            "window": p.get("window"),
            "model": self.model.model,
        }
        try:
            log.info("observer: looking at %s (%s)", p.get("frame_ref"), p.get("reason"))
            c = await asyncio.wait_for(
                self.model.ask(self.messages(env), (), OBSERVATION_SCHEMA, "observation"),
                self.timeout,
            )
            cost = _cost(c.usage)
            out["cost"] = self.budget.spend(cost)
            out["cost_known"] = cost is not None
            obs = parse_observation(c.text)
            out |= {"ok": True, **obs}
            log.info("observer: %s / %s", obs["activity"], obs["summary"])
            self.activity = obs["activity"] or self.activity
            self.previous = str(p["image"])
            if _is_news(obs["summary"]):
                self.recent.append(obs["summary"])
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("observer failed: %r", e)
            if "cost" not in out:
                out["cost"] = self.budget.spend(None)
            out |= {"ok": False, "error": repr(e)}
        out["latency_ms"] = round((time.monotonic() - started) * 1000)
        out["budget"] = self.budget.snapshot()
        out["dropped"] = self.dropped
        await self._publish(
            env.child("screen.observed", OBSERVER_SOURCE, correlation_id=env.id, payload=out)
        )

    @property
    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    async def wait_idle(self) -> None:
        """待っているフレームが無くなるまで待つ(テスト用)。"""
        while self._task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def aclose(self) -> None:
        self._closed = True
        t = self._task
        if t is not None:
            t.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await t
