"""観察係: 手前のウィンドウの画像を VLM に見せ、何をしているかと何が変わったかを書かせる。

頭とは別の係。頭は観察の結果(文字)を状態ストアと出来事から読むだけで、画像は見ない。
予算(Budget)が足りないあいだに届いたフレームは1枚だけ待たせ、より大事なもの
(ウィンドウが変わった > 変化が大きい > 定期)が来たら入れ替える。小さい変化から間引かれる。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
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
        "answer": {"type": "string"},
        "show_head_reason": {"type": "string"},
        "watch_hits": {"type": "array", "items": {"type": "string"}},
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
- 「Modやログが読んだ値」があれば、それはゲームの中から読んだ正確な値。
  画面から数値を読み直さなくてよい。その分、Modやログには分からないこと
  (見た目、周りの様子、何をしようとしていそうか、困っていそうか)を見る。
  画面とModの値が食い違っていたら details の mismatch に書く
- 「Modやログが伝えた最近の出来事」にある出来事(死亡、進捗など)は、相棒はもう知っている。
  画面にその出来事が出ていても notable にしない
- 送られた理由が manual のときは、プレイヤーが「今の画面を見て」と頼んだ。変化が無くても、
  いま画面に何が出ているかを activity と details にしっかり書く。チャット欄の
  「[GUIDE] 観察係に見せます」はこの頼みの表示なので、出来事として扱わない
- 「相棒からの質問」があれば、相棒(話す係)がこの画面で確かめたいこと。画像で分かる範囲で
  answer に一、二文で答える。数を聞かれたら、画像の中の一つ一つを端から順に数えてから答える。
  読めない・写っていないなら、そう答える。この画像だけを見て答え、前の観察の内容で埋めない
- チャット欄の「[GUIDE] …」「[あなた → GUIDE] …」は、プレイヤーと相棒(このシステム)の会話。
  ゲームの出来事として扱わない
- 「観察の頻度」が low のときは、相棒は省エネ中で、あなたも数秒〜十数秒おきにしか見ない。
  notable は、場面の大きな切り替わり(戦闘やボス戦、イベントの始まりと終わり、結果や報酬の画面)と、
  下の notable の例に当たる変化だけにする。戦闘の途中のダメージ数値やエフェクト、
  進み具合の数字が少し変わっただけ、ふつうの移動やメニュー操作は notable にしない
- 「見張り」があれば、プレイヤーが相棒に「こうなったら教えて」と頼んだ条件。今回の画像で
  その条件が満たされているものの id を watch_hits に入れる。画像ではっきり分かるときだけ入れ、
  分からない・満たしていないなら入れない。前回の画像だけに出ていたものは入れない

JSONで答える:
{"activity": "いま何をしているか(一文)",
 "game": "ゲーム名。ゲームでなければ null",
 "playing": ゲームを実際に操作している画面なら true(ランチャー、攻略記事、動画は false),
 "summary": "前の観察から変わったこと(一文。変わっていなければ「変化なし」)",
 "notable": 相棒が声をかける価値がある変化なら true
   (死亡、進捗や実績、新しいレシピ、珍しい入手、危険、失敗、困っていそう)。
   前回の画像にもすでに出ていた出来事(同じ死亡画面、同じ通知)は、もう伝えたので false
 "details": {読めた文字や数値},
 "answer": "相棒からの質問への答え(質問が無ければ省く)",
 "show_head_reason": ふだんは空文字 "",
 "watch_hits": ["今回の画像で満たされている見張りの id"](見張りが無ければ省く)}

show_head_reason について: 相棒は画像を見ずにあなたの文だけを読む。
画像を相棒にも見せるのは高くつくので、ほとんどの観察では空文字にする。次の両方に当てはまるときだけ、見せる理由を一文で書く。
- notable が true(相棒が声をかける変化)である
- その変化の中身が、文では伝えきれない
  (新しく出た地図や図、細かい表や一覧、組み上がった装置の配置など)
メニュー、チャット欄、ロード画面、景色が変わっただけ、視点が動いただけ、ふつうのプレイ画面は、必ず空文字。
迷ったら空文字。
"""

_RANK = {"manual": 4, "new_window": 3, "change": 2, "keyframe": 1}
"""manual はプレイヤーが「見て」と頼んだフレーム。何より先に、予算の待ちもせずに見る。"""
_URGENT = ("manual", "new_window")
"""観察の頻度が low でも、間をあけずに見るフレーム。"""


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
    hits = d.get("watch_hits")
    return {
        "activity": str(d.get("activity") or ""),
        "game": str(game) if game else None,
        "playing": bool(d.get("playing", False)),
        "summary": str(d.get("summary") or ""),
        "notable": bool(d.get("notable", False)),
        "details": dict(details) if isinstance(details, dict) else {},  # pyright: ignore[reportUnknownArgumentType]
        "answer": str(d.get("answer") or ""),
        # 理由を書かせる。「見せる?」と真偽だけ聞くと、ほとんど true と答えるモデルがあった
        "show_head": bool(d.get("notable")) and bool(str(d.get("show_head_reason") or "").strip()),
        "show_head_reason": str(d.get("show_head_reason") or ""),
        "watch_hits": [str(x) for x in cast(list[Any], hits)] if isinstance(hits, list) else [],
    }


_NO_NEWS = ("変化なし", "初回", "初めて", "最初の観察", "変わっていない")


def is_news(summary: str) -> bool:
    """履歴に残す価値のある要約か(「変化なし」「初回観察」は残さない)。"""
    return bool(summary) and not any(w in summary for w in _NO_NEWS)


def _cost(usage: dict[str, Any]) -> float | None:
    c = usage.get("cost")
    return float(c) if isinstance(c, int | float) else None


def app_of(payload: dict[str, Any]) -> str:
    """フレームがどのアプリのものか(プロセス名、小文字)。ゲームごとに覚えておく単位。"""
    w = payload.get("window")
    if not isinstance(w, dict):
        return ""
    return str(cast(dict[str, Any], w).get("process") or "").lower()


@dataclass
class AppMemory:
    """1つのアプリ(ゲーム)について観察係が覚えていること。別のゲームに切り替えて戻っても続きから見る。"""

    activity: str | None = None
    recent: deque[str] = field(default_factory=lambda: deque[str](maxlen=5))
    previous: str | None = None
    """前に見たこのアプリの画像(data URI)。今回と見比べさせる。"""


class Observer:
    """1セッションに1人。フレームを受け取り(offer)、予算の範囲で VLM に見せる。

    結果は screen.observed の封筒にしてハブに publish する(JSONLに残り、セッションの受信箱に戻る)。
    覚えていること(前の画像、様子、最近の変化)はアプリごとに分けて持つ。2つ3つのゲームを
    行き来しても、戻ったときに続きから見比べられる。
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
        self.history = history
        self.pending: Envelope | None = None
        self.apps: dict[str, AppMemory] = {}
        self.dropped = 0
        self._task: asyncio.Task[None] | None = None
        self._window: str | None = None
        self._app = ""
        self._groups: dict[str, str] = {}
        """待っているフレームの id → どのゲームの記憶で見るか。"""
        self._hints: dict[str, dict[str, Any]] = {}
        """待っているフレームの id → Modやログが読んだ値(観察係に添える)。"""
        self._questions: dict[str, str] = {}
        """待っているフレームの id → 頭の read_screen の質問。"""
        self._watches: dict[str, list[dict[str, str]]] = {}
        """待っているフレームの id → 画面で確かめる見張り(id と条件)。"""
        self._closed = False
        self.min_gap = 0.0
        """前に見てから次に見るまで空ける秒数(観察の頻度。予算の待ちとは別)。"""
        self.pace_note = ""
        """観察係に添える観察の頻度(空なら添えない)。"""
        self._last_at: float | None = None
        self._resting = False
        """観察の頻度の間をあけて待っているところ。急ぎのフレームが来たら待ちをやめる。"""

    def memory(self, app: str) -> AppMemory:
        m = self.apps.get(app)
        if m is None:
            m = self.apps[app] = AppMemory(recent=deque(maxlen=self.history))
        return m

    @property
    def activity(self) -> str | None:
        return self.memory(self._app).activity

    @property
    def recent(self) -> deque[str]:
        return self.memory(self._app).recent

    @property
    def previous(self) -> str | None:
        return self.memory(self._app).previous

    def offer(
        self,
        env: Envelope,
        game: str | None = None,
        hints: dict[str, Any] | None = None,
        question: str | None = None,
        watches: list[dict[str, str]] | None = None,
    ) -> None:
        """フレームを渡す。game はどのゲームの記憶で見比べるか(無ければプロセス名)。

        hints は Mod やログが読んだ値と最近の出来事。渡せば観察係に添えて見せる。
        question は頭が read_screen で頼んだ質問。観察係は answer に答える。
        """
        key = frame_window_key(env.payload)
        self._groups[env.id] = game or app_of(env.payload)
        if hints:
            self._hints[env.id] = hints
        if question is not None:
            self._questions[env.id] = question
        if watches:
            self._watches[env.id] = list(watches)
        if len(self._groups) > 64:  # 見ずに捨てたフレームの分を掃除する
            keep = {e.id for e in (self.pending, env) if e is not None}
            self._groups = {k: v for k, v in self._groups.items() if k in keep}
            self._hints = {k: v for k, v in self._hints.items() if k in keep}
            self._questions = {k: v for k, v in self._questions.items() if k in keep}
            self._watches = {k: v for k, v in self._watches.items() if k in keep}
        if key != self._window:
            # 別のウィンドウに変わった。前のウィンドウの待ちは捨てる(ゲームの記憶は残す)
            self._window = key
            self._app = self._groups[env.id]
            if self.pending is not None:
                self.dropped += 1
            self.pending = env
        elif self.pending is None or _priority(env) >= _priority(self.pending):
            if self.pending is not None:
                self.dropped += 1
            self.pending = env
        else:
            self.dropped += 1
        if self._resting and self.pending is env and self._urgent(env) and self._task is not None:
            # 頻度の間をあけて待っていたが、急ぎのフレームが来た。待ちをやめてすぐ見る
            self._task.cancel()
            self._task = None
        self._kick()

    def _urgent(self, env: Envelope) -> bool:
        return str(env.payload.get("reason")) in _URGENT or env.id in self._questions

    def _rest(self) -> float:
        """観察の頻度のために、あと何秒あけるか。"""
        if self._last_at is None or self.min_gap <= 0:
            return 0.0
        return max(0.0, self._last_at + self.min_gap - time.monotonic())

    def _group(self, env: Envelope) -> str:
        return self._groups.get(env.id) or app_of(env.payload)

    def forget_window(self) -> None:
        """手前のウィンドウが変わった。待っているフレームは見ずに捨てる(アプリの記憶は残す)。"""
        self._window = None
        self.pending = None

    def _kick(self) -> None:
        if self._closed or self.pending is None:
            return
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self._run(), name="observer")

    async def _run(self) -> None:
        me = asyncio.current_task()
        try:
            pending = self.pending
            manual = pending is not None and pending.payload.get("reason") == "manual"
            wait = self.budget.wait()
            if manual and wait != float("inf"):
                wait = 0.0  # 頼まれたら待たせない(予算0で観察を切っているときだけは見ない)
            if pending is not None and not self._urgent(pending) and wait != float("inf"):
                wait = max(wait, self._rest())
            if wait > 0:
                self._resting = True
                try:
                    await asyncio.sleep(min(wait, 3600.0))
                finally:
                    self._resting = False
            env, self.pending = self.pending, None
            if env is not None:
                self._last_at = time.monotonic()
                await self._observe(env)
        finally:
            if self._task is me:
                self._task = None
                self._kick()

    def messages(self, env: Envelope) -> list[dict[str, Any]]:
        """文字と画像を組にした chat messages(OpenAI互換の content parts)。"""
        p = env.payload
        parts: list[dict[str, Any]] = [{"type": "text", "text": self.text(env)}]
        mem = self.memory(self._group(env))
        shown = [("前回", mem.previous), ("今回", str(p["image"]))]
        if env.id in self._questions:
            # 質問に答えるときは今回の1枚だけ。前回と見比べさせると、答えより変化探しに気を取られる
            shown = [("今回", str(p["image"]))]
        elif p.get("crop"):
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
        mem = self.memory(self._group(env))
        lines = [
            f"ウィンドウ: {w.get('title', '')} ({w.get('process', '')})",
            f"送られた理由: {p.get('reason', '')}",
            f"前の観察での様子: {mem.activity or 'まだ無い(このアプリを初めて見る)'}",
        ]
        if self.pace_note:
            lines.append(self.pace_note)
        if mem.recent:
            lines.append("最近の変化(古い順):")
            lines += [f"- {s}" for s in mem.recent]
        hints = self._hints.get(env.id)
        if hints:
            values = json.dumps(hints.get("values") or {}, ensure_ascii=False, sort_keys=True)
            lines.append(f"Modやログが読んだ値({hints.get('game')}): {values}")
            events = cast(list[dict[str, Any]], hints.get("events") or [])
            if events:
                lines.append("Modやログが伝えた最近の出来事(古い順):")
                lines += [
                    f"- ({e.get('ago_sec')}秒前) [{e.get('kind')}] {e.get('text')}" for e in events
                ]
        question = self._questions.get(env.id)
        if question is not None:
            lines.append(f"相棒からの質問: {question or '(質問なし。いまの画面を詳しく)'}")
        watches = self._watches.get(env.id)
        if watches:
            lines.append("見張り(満たされていれば id を watch_hits に入れる):")
            lines += [f"- {w['id']}: {w['screen']}" for w in watches]
        return "\n".join(lines)

    async def _observe(self, env: Envelope) -> None:
        p = env.payload
        started = time.monotonic()
        out: dict[str, Any] = {
            "frame_ref": p.get("frame_ref"),
            "reason": p.get("reason"),
            "window": p.get("window"),
            "model": self.model.model,
            "group": self._group(env),
        }
        if env.id in self._hints:
            out["hints"] = self._hints[env.id]
        if env.id in self._questions:
            out["question"] = self._questions[env.id]
            out["requested_by"] = env.correlation_id  # 頭の read_screen(tool.call)の id
        watches = self._watches.get(env.id) or []
        if watches:
            out["watches"] = [w["id"] for w in watches]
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
            asked = {w["id"] for w in watches}
            obs["watch_hits"] = [h for h in obs["watch_hits"] if h in asked]
            out |= {"ok": True, **obs}
            log.info("observer: %s / %s", obs["activity"], obs["summary"])
            mem = self.memory(self._group(env))
            mem.activity = obs["activity"] or mem.activity
            mem.previous = str(p["image"])
            if is_news(obs["summary"]):
                mem.recent.append(obs["summary"])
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
        self._groups.pop(env.id, None)
        self._hints.pop(env.id, None)
        self._questions.pop(env.id, None)
        self._watches.pop(env.id, None)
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
