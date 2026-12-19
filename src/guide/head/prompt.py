"""頭のプロンプトを組み立てる。

設計メモ「頭のシステムプロンプト」の4層(コア・ゲームプロファイル・キャラクター・Advanced追記)を
上から重ね、最後に毎回の状況を足す。層1〜4は毎回同じ文面なので先頭に置いてキャッシュに乗せ、
毎回変わる状況は最後(user メッセージ)に置く。
文面は prompts/ の Markdown に置いてある(core.md と output.md は編集不可の層)。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.resources import files
from typing import Any, cast

from guide.state import StateStore
from guide.turn import InvokeHead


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

    def system_text(self) -> str:
        parts = [CORE_LAYER, self.game_profile, self.character, self.advanced, OUTPUT_LAYER]
        return "\n\n".join(p.strip() for p in parts if p.strip())


EVENTS_SHOWN = 15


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


def _observed_lines(observed: dict[str, Any], front: Any, now: datetime) -> list[str]:
    """観察係がアプリ(ゲーム)ごとに最後に見た様子。手前のものを先に、あとは新しい順。"""

    apps = {k: cast(dict[str, Any], v) for k, v in observed.items() if isinstance(v, dict)}
    newest = sorted(apps.items(), key=lambda kv: str(kv[1].get("seen_at") or ""), reverse=True)
    newest.sort(key=lambda kv: kv[0] != front)  # 手前のものを先に(安定ソートなので残りは新しい順)
    lines = ["", "# 観察係が最後に見た様子(アプリごと)"]
    for app, d in newest:
        mark = "(いま手前)" if app == front else ""
        name = d.get("game") or app
        lines.append(f"## {name}{mark} {_ago(str(d.get('seen_at')), now)}")
        lines.append(f"様子: {d.get('activity') or '不明'}")
        if d.get("seen"):
            lines.append(f"画面に見えていたもの: {_dump(d['seen'])}")
    return lines


def _dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def situation_text(store: StateStore, cmd: InvokeHead) -> str:
    lines: list[str] = ["# いまの状況"]
    lines.append(f"ゲーム: {store.game or '不明'}")
    lines.append(f"ゴール: {store.goal or 'まだ決まっていない'}")
    now = datetime.now(UTC)
    facts = dict(store.facts)
    observed = facts.pop("observed", None)
    lines.append(f"facts: {_dump(facts)}")
    lines.append(f"進捗: {_dump(store.progress)}")
    if isinstance(observed, dict) and observed:
        lines += _observed_lines(cast(dict[str, Any], observed), facts.get("foreground_game"), now)
    if store.events:
        lines.append("")
        lines.append("# 最近のゲームの出来事(古い順。かっこは何秒前か)")
        for n in store.events[-EVENTS_SHOWN:]:
            lines.append(f"- ({_ago(n.ts, now)}) [{n.kind}] {n.text}")
    lines.append("")
    lines.append("# recent(最近のやりとり。古い順)")
    if store.recent:
        for ex in store.recent:
            who = "プレイヤー" if ex.role == "player" else "あなた"
            lines.append(f"{who}: {ex.text}")
    else:
        lines.append("(まだない)")
    lines.append("")
    lines.append("# 今回のきっかけ")
    match cmd.trigger:
        case "utterance":
            lines.append(f"プレイヤーに話しかけられた: {cmd.utterance}")
        case "result":
            lines.append("待っていた結果が届いた。必要ならプレイヤーに伝える。")
        case "event":
            ev = cmd.event
            if ev is not None:
                lines.append(f"ゲームのイベント: {ev.kind} {_dump(ev.data)}")
            lines.append("自分から話すかどうかを決める。話さないなら speak を false にする。")
    if cmd.results:
        lines.append("")
        lines.append("# 届いた結果")
        for r in cmd.results:
            lines.append(f"- {r.correlation_id}: {_dump(r.data)}")
    return "\n".join(lines)


def build_messages(
    layers: PromptLayers, store: StateStore, cmd: InvokeHead
) -> list[dict[str, str]]:
    """OpenAI互換の chat.completions に渡す messages を作る。"""
    return [
        {"role": "system", "content": layers.system_text()},
        {"role": "user", "content": situation_text(store, cmd)},
    ]
