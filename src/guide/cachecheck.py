"""頭のプロンプトキャッシュが効いているかを、記録(JSONL)から確かめる。

    uv run python -m guide.cachecheck 記録.jsonl

頭を呼ぶたびに、前回の呼び出しと先頭から何文字目まで同じか(共通の先頭)を数え、
入力トークン数に掛けて「キャッシュに乗りうるトークン数」を見積もる。
暗黙のキャッシュ(Gemini・OpenAI)は、この共通の先頭がモデルごとの最小トークン数
(Gemini 4 系は 4,096)を超えたときだけ効き、Gemini 4 系は末尾の約2,050トークンを毎回計算し直す。
実際にキャッシュから読んだ分(cached_tokens)と並べて出すので、効いていないときに
「並びのせいで先頭が揃っていない」のか「揃っているのに最小トークン数に届かない」のかが分かる。
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from guide.protocol import Envelope

CHARS_PER_TOKEN = 1.9
"""usage が無いとき(--replay)の、日本語まじりのプロンプトの文字数→トークン数の目安。"""


@dataclass
class Call:
    invocation_id: int
    text: str
    """system と user をつないだ文字列(画像は含まない)。"""
    prompt_tokens: int | None = None
    cached_tokens: int | None = None
    shared_chars: int = 0

    @property
    def est_tokens(self) -> int:
        return self.prompt_tokens or round(len(self.text) / CHARS_PER_TOKEN)

    @property
    def shared_tokens(self) -> int:
        """前回と同じ先頭を、トークン数に直した見積もり。"""
        if not self.text:
            return 0
        return round(self.est_tokens * self.shared_chars / len(self.text))


def _flatten(messages: Sequence[Mapping[str, Any]]) -> str:
    out: list[str] = []
    for m in messages:
        c = m.get("content")
        if isinstance(c, list):
            parts = cast(list[Any], c)
            c = "".join(
                str(cast(dict[str, Any], p).get("text", "")) for p in parts if isinstance(p, dict)
            )
        out.append(f"<{m.get('role')}>{c}")
    return "\n".join(out)


def _common_prefix(a: str, b: str) -> int:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return i


def collect(envs: Iterable[Envelope]) -> list[Call]:
    """head.invoke と head.reply を組にして、前回との共通の先頭を数える。"""
    calls: list[Call] = []
    by_id: dict[str, Call] = {}
    for e in envs:
        if e.type == "head.invoke":
            c = Call(int(e.payload.get("invocation_id") or 0), _flatten(e.payload["messages"]))
            if calls:
                c.shared_chars = _common_prefix(calls[-1].text, c.text)
            calls.append(c)
            by_id[e.id] = c
        elif e.type == "head.reply" and e.correlation_id in by_id:
            usage = cast(dict[str, Any], e.payload.get("usage") or {})
            c = by_id[e.correlation_id]
            if usage.get("prompt_tokens") is not None:
                c.prompt_tokens = int(usage["prompt_tokens"])
                details = cast(dict[str, Any], usage.get("prompt_tokens_details") or {})
                c.cached_tokens = int(details.get("cached_tokens") or 0)
    return calls


def report(calls: Sequence[Call], min_tokens: int = 4096, tail_tokens: int = 2050) -> str:
    """呼び出しごとの表と合計。

    乗りうる分の見積もりは「共通の先頭が最小トークン数以上のとき、末尾 tail_tokens を除いた分」。
    """
    lines = ["#  入力  キャッシュ実績  前回と同じ先頭(見積もり)  乗りうる分(見積もり)"]
    total = cached = shared = usable = 0
    for c in calls:
        usable_c = 0
        if c.shared_tokens >= min_tokens:
            usable_c = max(0, min(c.shared_tokens, c.est_tokens - tail_tokens))
        total += c.est_tokens
        cached += c.cached_tokens or 0
        shared += c.shared_tokens
        usable += usable_c
        got = "-" if c.cached_tokens is None else str(c.cached_tokens)
        lines.append(
            f"{c.invocation_id:>3} {c.est_tokens:>6} {got:>8} {c.shared_tokens:>10} {usable_c:>10}"
        )
    if total:
        under = sum(1 for c in calls if c.shared_tokens < min_tokens)
        lines.append("")
        lines.append(f"呼び出し {len(calls)} 回、入力 計 {total} トークン")
        lines.append(f"キャッシュ実績: {cached} ({cached / total:.0%})")
        lines.append(f"前回と同じ先頭: {shared} ({shared / total:.0%})")
        lines.append(
            f"乗りうる分(最小 {min_tokens}、末尾 {tail_tokens} を除く): "
            f"{usable} ({usable / total:.0%})"
        )
        lines.append(f"共通の先頭が最小トークン数に届かない呼び出し: {under} 回")
    return "\n".join(lines)


def load(path: Path) -> list[Envelope]:
    out: list[Envelope] = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                out.append(Envelope.model_validate_json(line))
    return out


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("record", type=Path)
    ap.add_argument("--min-tokens", type=int, default=4096)
    ap.add_argument("--tail-tokens", type=int, default=2050)
    args = ap.parse_args(argv)
    print(report(collect(load(args.record)), args.min_tokens, args.tail_tokens))
    return 0


if __name__ == "__main__":
    sys.exit(main())
