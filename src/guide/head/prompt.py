"""頭のプロンプトを組み立てる。

設計メモ「頭のシステムプロンプト」の4層(コア・ゲームプロファイル・キャラクター・Advanced追記)を
上から重ね、最後に毎回の状況を足す。層1〜4は毎回同じ文面なので先頭に置いてキャッシュに乗せ、
毎回変わる状況は最後(user メッセージ)に置く。

プロンプトキャッシュは「先頭から何文字目まで前回と同じか」で効く。そこで user メッセージも
変わりにくい順に並べる: やりとり(足されるだけ)→ ゲームの出来事(足されるだけ)→
``CACHE_SPLIT`` から下に毎回変わるもの(facts・画面の様子・今回のきっかけ)。
「何秒前」のような毎回変わる書き方は、上の2つには使わず時刻で書く。
文面は prompts/ の Markdown に置いてある(core.md と output.md は編集不可の層)。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.resources import files
from typing import Any, cast

from guide.games import same_game
from guide.hub.plugins import ToolSpec
from guide.state import StateStore
from guide.turn import GameEvent, InvokeHead


def _load(name: str) -> str:
    return files("guide.head").joinpath("prompts", name).read_text(encoding="utf-8").strip()


CORE_LAYER = _load("core.md")

OUTPUT_LAYER = _load("output.md")

DEFAULT_CHARACTER = _load("character.md")


@dataclass(frozen=True)
class PromptLayers:
    """層2〜4の文面。空文字の層は入れない。コア層と出力形式は固定で、出力形式は必ず最後に置く。"""

    game_profile: str = ""
    character: str = DEFAULT_CHARACTER
    advanced: str = ""

    def system_text(self, tools: Sequence[ToolSpec] = ()) -> str:
        parts = [
            CORE_LAYER,
            self.game_profile,
            self.character,
            self.advanced,
            tools_text(tools),
            OUTPUT_LAYER,
        ]
        return "\n\n".join(p.strip() for p in parts if p.strip())


def tools_text(tools: Sequence[ToolSpec]) -> str:
    """つながっているプラグインが名乗ったツールの一覧。無ければ空。

    つないだり切ったりしないかぎり同じ文面なので、システムプロンプト側に置く(キャッシュに乗る)。
    """
    if not tools:
        return ""
    lines = [
        "# 使えるツール(プラグイン)",
        '使うときは tool_calls に {"name": "ツール名", "arguments": "引数のJSON文字列"} を入れる。'
        "結果は待たずに会話を続け、あとのターンの「届いた結果」で受け取る。"
        "同じツールを結果が届く前にくり返し呼ばない。"
        "時間のかかるツールは結果に「受け付けた」(accepted と task_id)だけを返し、"
        "終わるとゲームのイベント kind=task で答えが届く。受け付けたら、少し待ってほしいと"
        "プレイヤーにひとこと伝える。",
    ]
    for t in sorted(tools, key=lambda t: t.name):
        params = json.dumps(t.parameters, ensure_ascii=False, sort_keys=True)
        lines.append(f"- {t.name}: {t.description} 引数(JSON Schema): {params}")
    return "\n".join(lines)


CACHE_SPLIT = "# いまの状況"
"""user メッセージのうち、ここから下は毎回変わる。上はキャッシュに乗せられる。

client が cache_control の区切りに使う。"""


def _ago(ts: str, now: datetime) -> str:
    """ISO の時刻が now から何秒前か(「12秒前」「3分前」)。読めなければ「時刻不明」。"""
    try:
        sec = (now - datetime.fromisoformat(ts)).total_seconds()
    except (TypeError, ValueError):
        return "時刻不明"
    if sec < 0:
        return "いま"
    if sec < 120:
        return f"{int(sec)}秒前"
    if sec < 7200:
        return f"{int(sec // 60)}分前"
    return f"{int(sec // 3600)}時間前"


def _clock(ts: str) -> str:
    """ISO の時刻を、この PC の時刻帯の「時:分:秒」にする。読めなければ「時刻不明」。"""
    try:
        return datetime.fromisoformat(ts).astimezone().strftime("%H:%M:%S")
    except (TypeError, ValueError):
        return "時刻不明"


def _game_lines(
    observed: dict[str, Any], sensed: dict[str, Any], front: Any, now: datetime
) -> list[str]:
    """ゲーム(アプリ)ごとに、観察係が最後に見た様子と Mod やログが読んだ値を並べる。

    観察係の名前(システムモデルが付けた名前)と Mod/ログの名前(規則が名乗る名前)は名寄せして
    同じ見出しにまとめる。手前のものを先に、あとは新しい順。
    """
    apps = {k: cast(dict[str, Any], v) for k, v in observed.items() if isinstance(v, dict)}
    newest = sorted(apps.items(), key=lambda kv: str(kv[1].get("seen_at") or ""), reverse=True)
    newest.sort(key=lambda kv: kv[0] != front)  # 手前のものを先に(安定ソートなので残りは新しい順)
    left = {k: cast(dict[str, Any], v) for k, v in sensed.items() if isinstance(v, dict)}
    lines = ["", "# ゲームごとの様子(観察係が画面で見たもの + Modやログが読んだ正確な値)"]
    for app, d in newest:
        mark = "(いま手前)" if app == front else ""
        name = d.get("game") or app
        lines.append(f"## {name}{mark} 画面は{_ago(str(d.get('seen_at')), now)}")
        lines.append(f"様子: {d.get('activity') or '不明'}")
        if d.get("seen"):
            lines.append(f"画面に見えていたもの: {_dump(d['seen'])}")
        for sname in [n for n in left if same_game(n, app) or same_game(n, str(name))]:
            lines.append(f"Modやログが読んだ値: {_dump(left.pop(sname))}")
    for sname, facts in left.items():
        mark = "(いま手前)" if same_game(sname, str(front or "")) else ""
        lines.append(f"## {sname}{mark}")
        lines.append(f"Modやログが読んだ値: {_dump(facts)}")
    return lines


def _dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def history_text(store: StateStore) -> str:
    """やりとりとゲームの出来事。どちらも後ろに足されるだけなので、前回のプロンプトと先頭が揃う。

    古いものは StateStore がまとめて捨てる(1件ずつずらさない)ので、捨てた回以外は先頭が変わらない。
    """
    lines: list[str] = ["# recent(最近のやりとり。古い順)"]
    if store.recent:
        for ex in store.recent:
            who = "プレイヤー" if ex.role == "player" else "あなた"
            lines.append(f"{who}: {ex.text}")
    else:
        lines.append("(まだない)")
    if store.events:
        lines.append("")
        lines.append("# 最近のゲームの出来事(古い順。かっこは起きた時刻)")
        for n in store.events:
            lines.append(f"- ({_clock(n.ts)}) [{n.kind}] {n.text}")
    return "\n".join(lines)


def current_text(store: StateStore, cmd: InvokeHead, pace: str | None = None) -> str:
    """毎回変わる部分。いまの時刻・facts・画面の様子・今回のきっかけ。"""
    now = datetime.now(UTC)
    lines: list[str] = [CACHE_SPLIT]
    lines.append(f"いまの時刻: {now.astimezone().strftime('%H:%M:%S')}")
    lines.append(f"ゲーム: {store.game or '不明'}")
    lines.append(f"ゴール: {store.goal or 'まだ決まっていない'}")
    facts = dict(store.facts)
    observed = facts.pop("observed", None)
    sensed = facts.pop("sensed", None)
    lines.append(f"facts: {_dump(facts)}")
    lines.append(f"進捗: {_dump(store.progress)}")
    obs = cast(dict[str, Any], observed) if isinstance(observed, dict) else {}
    sen = cast(dict[str, Any], sensed) if isinstance(sensed, dict) else {}
    if obs or sen:
        lines += _game_lines(obs, sen, facts.get("foreground_game"), now)
    if pace:
        lines.append(pace)
    if store.watches.items:
        lines.append("")
        lines.append("# 見張り中(プレイヤーに頼まれた条件。満たされたらあなたが呼ばれる)")
        for w in store.watches.items:
            again = "毎回知らせる" if w.repeat else "一度知らせたら消える"
            lines.append(f"- {w.id}: {w.text} / 条件: {w.condition} / {again}")
    lines.append("")
    lines.append("# 今回のきっかけ")
    match cmd.trigger:
        case "utterance":
            lines.append(f"プレイヤーに話しかけられた: {cmd.utterance}")
        case "result":
            lines.append("待っていた結果が届いた。必要ならプレイヤーに伝える。")
        case "event":
            if len(cmd.events) > 1:
                lines.append(
                    "ゲームのイベント(同じ頃に届いた分をまとめた。Modと観察係が同じ出来事を"
                    "別々に伝えていることがある):"
                )
            for ev in cmd.events:
                lines.append(f"ゲームのイベント: {ev.kind} {_dump(ev.data)}")
            if any(ev.data.get("requested") for ev in cmd.events):
                lines.append(
                    "プレイヤーが「今の画面を見て」と頼んだ(requested)。話しかけられたのと同じなので、"
                    "観察係が見た様子をもとに必ず答える(speak を true にする)。"
                )
            elif any(ev.data.get("promised") for ev in cmd.events):
                lines += _promised_lines(cmd.events)
            else:
                lines.append("自分から話すかどうかを決める。話さないなら speak を false にする。")
    if cmd.trigger != "event" and cmd.events:
        lines.append("")
        lines.append("# 同じ頃に届いたゲームのイベント")
        lines += [f"- {ev.kind} {_dump(ev.data)}" for ev in cmd.events]
        lines += _promised_lines(cmd.events)
    if cmd.results:
        lines.append("")
        lines.append("# 届いた結果")
        for r in cmd.results:
            lines.append(f"- {r.correlation_id}: {_dump(r.data)}")
    return "\n".join(lines)


_PROMISED_WATCH = (
    "プレイヤーに頼まれていた見張り(kind=watch、promised)の条件が満たされた。"
    "頼まれたこと(asked)を踏まえて、条件が満たされたことを必ずプレイヤーに伝える"
    "(speak を true にする)。"
)
_PROMISED_TASK = (
    "あとで答えると引き受けていた仕事(kind=task、promised)が終わった。"
    "頼まれたこと(asked)への答えとして、結果(result)の要点を必ずプレイヤーに伝える"
    "(speak を true にする)。失敗(ok=false)なら、できなかったことと理由を伝える。"
)


def _promised_lines(events: Sequence[GameEvent]) -> list[str]:
    """約束していたイベント(見張り・あとで答える仕事)を必ず伝えるように、という指示。"""
    kinds = {ev.kind for ev in events if ev.data.get("promised")}
    out: list[str] = []
    if kinds - {"task"}:
        out.append(_PROMISED_WATCH)
    if "task" in kinds:
        out.append(_PROMISED_TASK)
    return out


def situation_text(store: StateStore, cmd: InvokeHead, pace: str | None = None) -> str:
    """user メッセージの全文。変わりにくい history_text が先、毎回変わる current_text が後。"""
    return history_text(store) + "\n\n" + current_text(store, cmd, pace)


def build_messages(
    layers: PromptLayers,
    store: StateStore,
    cmd: InvokeHead,
    tools: Sequence[ToolSpec] = (),
    *,
    pace: str | None = None,
) -> list[dict[str, str]]:
    """OpenAI互換の chat.completions に渡す messages を作る。"""
    return [
        {"role": "system", "content": layers.system_text(tools)},
        {"role": "user", "content": situation_text(store, cmd, pace)},
    ]
