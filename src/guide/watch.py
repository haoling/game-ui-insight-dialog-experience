"""見張り: プレイヤーに「〜になったら教えて」と頼まれた条件を覚えておき、
満たされたら頭を呼ぶ。

ゲームごとの判定は書かない。頭が頼みを条件に直して ``watch`` ツールで登録する。条件は2種類。

- ``when``: 状態ストアの値(Modやログが読んだ値・facts)で判定する。
  数値や文字の比較の並び(全部満たす)。
  値が変わるたびに神経がその場で確かめる。速くてお金がかからない
- ``screen``: 値に無いことを画面で判定する。文で書き、観察係が画面を見るたびに当たったかを答える

どちらも「満たしていない → 満たした」に変わったときだけ知らせる(満たしたままなら知らせ続けない)。
登録した時点ですでに満たしていたら、一度外れるまで待つ(頭には ``now`` で伝える)。
repeat でなければ一度知らせたら消す。repeat なら外れたらまた知らせる
(境目でばたつかないよう間隔をあける)。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, cast

WATCH = "watch"
UNWATCH = "unwatch"

WATCH_LIMIT = 16
"""同時に見張れる数。頭が消し忘れても増え続けないように。"""
REPEAT_INTERVAL_SEC = 60.0
"""repeat の見張りを続けて知らせるときの最短の間隔。値が境目を行き来しても何度も呼ばない。"""

OPS = ("<", "<=", ">", ">=", "==", "!=", "contains", "not_contains")

WATCH_TOOL: dict[str, Any] = {
    "name": WATCH,
    "description": (
        "プレイヤーに「〜になったら教えて」「〜したら言って」と頼まれたときに、"
        "その条件を見張りに登録する。条件が満たされた瞬間にあなたが呼ばれる"
        "(ゲームのイベント kind=watch)ので、そのときプレイヤーに伝える。"
        "Modやログが読んだ値や facts に判定に使える値があれば when で書く"
        "(path はその値のキー。入れ子は . でつなぎ、配列は番号。"
        "例: pos が [x, y, z] なら y は pos.1)。"
        "値に無いこと(画面にしか出ないこと)は screen に文で書くと、"
        "画面を見る係が見るたびに確かめる。"
        "結果は返らない。登録できたものは次から「見張り中」に出る。"
        "登録できなかったときだけ理由が届く"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "text": {
                "type": "string",
                "description": "プレイヤーに頼まれたこと(例: y16まで掘ったら教えて)",
            },
            "when": {
                "type": "array",
                "description": "値の条件(全部を満たしたら知らせる)。screen と同時には使わない",
                "items": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "op": {"type": "string", "enum": list(OPS)},
                        "value": {},
                    },
                    "required": ["path", "op", "value"],
                },
            },
            "screen": {
                "type": "string",
                "description": "画面で判定する条件(例: ボスの体力バーが出た)",
            },
            "repeat": {
                "type": "boolean",
                "description": (
                    "満たすたびに毎回知らせるなら true。ふつうは false(一度知らせたら消える)"
                ),
            },
        },
        "required": ["text"],
    },
}

UNWATCH_TOOL: dict[str, Any] = {
    "name": UNWATCH,
    "description": (
        "見張りをやめる。プレイヤーに取り消されたとき、もう要らなくなったときに使う。"
        "id は「見張り中」に出ている id"
    ),
    "parameters": {
        "type": "object",
        "properties": {"id": {"type": "string"}},
        "required": ["id"],
    },
}

TOOLS = (WATCH_TOOL, UNWATCH_TOOL)
"""神経が自分で持つツール(plugin.hello の tools と同じ形)。
プラグインが同じ名前を名乗っても、こちらを使う。"""


class WatchError(ValueError):
    """登録できない見張り。文は頭にそのまま見せる。"""


@dataclass(frozen=True)
class Clause:
    path: str
    op: str
    value: Any

    def to_json(self) -> dict[str, Any]:
        return {"path": self.path, "op": self.op, "value": self.value}

    def describe(self) -> str:
        return f"{self.path} {self.op} {_show(self.value)}"


@dataclass(frozen=True)
class Watch:
    id: str
    text: str
    when: tuple[Clause, ...] = ()
    screen: str | None = None
    repeat: bool = False
    armed: bool = True
    """外れているのを見た(次に満たしたら知らせる)。"""
    created_at: str = ""
    fired_at: str | None = None
    fired: int = 0

    @property
    def condition(self) -> str:
        if self.screen is not None:
            return f"画面: {self.screen}"
        return " かつ ".join(c.describe() for c in self.when)

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "text": self.text,
            "repeat": self.repeat,
            "armed": self.armed,
            "created_at": self.created_at,
            "fired_at": self.fired_at,
            "fired": self.fired,
        }
        if self.screen is not None:
            out["screen"] = self.screen
        else:
            out["when"] = [c.to_json() for c in self.when]
        return out

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Watch:
        when = cast(list[Any], data.get("when") or [])
        clauses = tuple(
            Clause(str(c.get("path")), str(c.get("op")), c.get("value"))
            for c in cast(list[dict[str, Any]], [c for c in when if isinstance(c, dict)])
        )
        screen = data.get("screen")
        return cls(
            id=str(data.get("id")),
            text=str(data.get("text") or ""),
            when=clauses,
            screen=str(screen) if screen else None,
            repeat=bool(data.get("repeat", False)),
            armed=bool(data.get("armed", True)),
            created_at=str(data.get("created_at") or ""),
            fired_at=data.get("fired_at"),
            fired=int(data.get("fired") or 0),
        )


def parse_watch(args: dict[str, Any], wid: str, now: datetime) -> Watch:
    """頭の watch の引数を見張りにする。おかしければ WatchError。"""
    text = str(args.get("text") or "").strip()
    if not text:
        raise WatchError("text(プレイヤーに頼まれたこと)が空")
    screen = str(args.get("screen") or "").strip() or None
    raw: Any = args.get("when")
    clauses: list[Clause] = []
    if raw is not None:
        if isinstance(raw, dict):
            raw = [cast(dict[str, Any], raw)]
        if not isinstance(raw, list):
            raise WatchError("when は {path, op, value} の配列にする")
        for c in cast(list[Any], raw):
            if not isinstance(c, dict):
                raise WatchError("when の各要素は {path, op, value} にする")
            item = cast(dict[str, Any], c)
            path = str(item.get("path") or "").strip()
            op = str(item.get("op") or "").strip()
            if not path:
                raise WatchError("when の path が空")
            if op not in OPS:
                raise WatchError(f"op は {', '.join(OPS)} のどれか(受け取ったのは {op!r})")
            if "value" not in item:
                raise WatchError("when の value が無い")
            clauses.append(Clause(path, op, item["value"]))
    if screen is not None and clauses:
        raise WatchError("when と screen は同時に使わない。どちらか一方にする")
    if screen is None and not clauses:
        raise WatchError("when(値の条件)か screen(画面の条件)のどちらかが要る")
    return Watch(
        id=wid,
        text=text,
        when=tuple(clauses),
        screen=screen,
        repeat=bool(args.get("repeat", False)),
        created_at=now.isoformat(),
    )


# ---- 値の判定 ------------------------------------------------------------

_INDEX = re.compile(r"\[(\d+)\]")
_MISSING = object()


def _walk(root: Any, parts: list[str]) -> Any:
    cur = root
    for part in parts:
        if isinstance(cur, dict):
            d = cast(dict[str, Any], cur)
            if part not in d:
                return _MISSING
            cur = d[part]
        elif isinstance(cur, list):
            seq = cast(list[Any], cur)
            if not part.lstrip("-").isdigit():
                return _MISSING
            i = int(part)
            if not -len(seq) <= i < len(seq):
                return _MISSING
            cur = seq[i]
        else:
            return _MISSING
    return cur


def lookup(facts: dict[str, Any], path: str) -> Any:
    """facts から path の値を探す。見つからなければ _MISSING。

    まず facts の根から。無ければ、Modやログが読んだ値(sensed のゲームごと)、観察係が画面で
    読んだ値(observed のゲームごとの seen)の中を順に探す。頭がプロンプトで見たとおりのキーで書ける。
    """
    parts = [p for p in _INDEX.sub(r".\1", path).split(".") if p]
    if not parts:
        return _MISSING
    found = _walk(facts, parts)
    if found is not _MISSING:
        return found
    roots: list[Any] = []
    sensed = facts.get("sensed")
    if isinstance(sensed, dict):
        roots += list(cast(dict[str, Any], sensed).values())
    observed = facts.get("observed")
    if isinstance(observed, dict):
        for v in cast(dict[str, Any], observed).values():
            if isinstance(v, dict):
                roots.append(cast(dict[str, Any], v).get("seen"))
    for root in roots:
        found = _walk(root, parts)
        if found is not _MISSING:
            return found
    return _MISSING


def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int | float):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v.strip())
        except ValueError:
            return None
    return None


def _show(v: Any) -> str:
    if isinstance(v, str):
        return f"「{v}」"
    return str(v)


def compare(actual: Any, op: str, expected: Any) -> bool | None:
    """比べる。比べられない(値が無い・型が合わない)ときは None(分からない)。"""
    if actual is _MISSING or actual is None:
        return None
    if op in ("<", "<=", ">", ">="):
        a, b = _num(actual), _num(expected)
        if a is None or b is None:
            return None
        match op:
            case "<":
                return a < b
            case "<=":
                return a <= b
            case ">":
                return a > b
            case _:
                return a >= b
    if op in ("==", "!="):
        a, b = _num(actual), _num(expected)
        if a is not None and b is not None:
            same = a == b
        elif isinstance(actual, str) and isinstance(expected, str):
            same = actual.strip().casefold() == expected.strip().casefold()
        else:
            same = actual == expected
        return same if op == "==" else not same
    if op in ("contains", "not_contains"):
        if isinstance(actual, str):
            has = str(expected).casefold() in actual.casefold()
        elif isinstance(actual, list | tuple | dict):
            items: list[Any] = list(cast(Any, actual))
            has = any(
                (isinstance(x, str) and str(expected).casefold() in x.casefold()) or x == expected
                for x in items
            )
        else:
            return None
        return has if op == "contains" else not has
    return None


def evaluate(watch: Watch, facts: dict[str, Any]) -> bool | None:
    """値の見張りを確かめる。どれかが分からなければ None(満たした/外れたとは言わない)。"""
    if watch.screen is not None:
        return None
    result = True
    for c in watch.when:
        r = compare(lookup(facts, c.path), c.op, c.value)
        if r is None:
            return None
        result = result and r
    return result


def current_values(watch: Watch, facts: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for c in watch.when:
        v = lookup(facts, c.path)
        out[c.path] = None if v is _MISSING else v
    return out


# ---- 見張りの台帳 --------------------------------------------------------


@dataclass
class Watches:
    """セッションの見張り。状態ストアに入れて保存する(神経を再起動しても続く)。"""

    items: list[Watch] = field(default_factory=list[Watch])
    seq: int = 0

    def add(
        self, args: dict[str, Any], facts: dict[str, Any], now: datetime
    ) -> tuple[Watch, bool | None]:
        """登録する。いま満たしているか(値の見張りだけ。分からなければ None)も返す。"""
        if len(self.items) >= WATCH_LIMIT:
            raise WatchError(f"見張りは {WATCH_LIMIT} 個まで。要らないものを unwatch してから")
        w = parse_watch(args, f"w{self.seq + 1}", now)
        self.seq += 1
        now_true = evaluate(w, facts)
        if now_true:
            w = replace(w, armed=False)  # もう満たしている。一度外れてから知らせる
        self.items.append(w)
        return w, now_true

    def remove(self, wid: str) -> Watch | None:
        for i, w in enumerate(self.items):
            if w.id == wid:
                return self.items.pop(i)
        return None

    def screens(self) -> list[Watch]:
        return [w for w in self.items if w.screen is not None]

    def check_values(self, facts: dict[str, Any], now: datetime) -> list[Watch]:
        """値の見張りを確かめ、いま満たした(知らせる)ものを返す。台帳も進める。"""
        return self._step(now, {w.id: evaluate(w, facts) for w in self.items if w.screen is None})

    def check_screen(self, asked: list[str], hits: list[str], now: datetime) -> list[Watch]:
        """観察係が画面で確かめた結果。asked は見せた見張りの id、hits は当たったもの。"""
        hit = set(hits)
        return self._step(now, {wid: wid in hit for wid in asked})

    def _step(self, now: datetime, results: dict[str, bool | None]) -> list[Watch]:
        fired: list[Watch] = []
        kept: list[Watch] = []
        for w in self.items:
            r = results.get(w.id)
            if r is None:
                kept.append(w)
                continue
            if not r:
                kept.append(replace(w, armed=True) if not w.armed else w)
                continue
            if not w.armed or _too_soon(w, now):
                kept.append(w)
                continue
            done = replace(w, armed=False, fired_at=now.isoformat(), fired=w.fired + 1)
            fired.append(done)
            if w.repeat:
                kept.append(done)
        self.items = kept
        return fired

    def to_json(self) -> dict[str, Any]:
        return {"seq": self.seq, "items": [w.to_json() for w in self.items]}

    @classmethod
    def from_json(cls, data: Any) -> Watches:
        if not isinstance(data, dict):
            return cls()
        d = cast(dict[str, Any], data)
        items = cast(list[Any], d.get("items") or [])
        return cls(
            items=[Watch.from_json(cast(dict[str, Any], w)) for w in items if isinstance(w, dict)],
            seq=int(d.get("seq") or 0),
        )


def _too_soon(w: Watch, now: datetime) -> bool:
    if not w.repeat or not w.fired_at:
        return False
    try:
        return (now - datetime.fromisoformat(w.fired_at)).total_seconds() < REPEAT_INTERVAL_SEC
    except (TypeError, ValueError):
        return False
