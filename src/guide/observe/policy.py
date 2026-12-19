"""撮ってよいかの判定。画素を見る前に、ウィンドウのタイトルとプロセス名だけで決める。

決める順番(先に当たったものが勝つ):
1. 自分で決めた「撮らない」(GUIDE_CAPTURE_DENY)
2. 自分で決めた「撮る」(GUIDE_CAPTURE_ALLOW)
3. 決まって私的な画面(パスワード管理、メール、チャット、ターミナルなど。下の一覧)
4. 前に決めたことの記憶(SQLite の capture_policy)
5. システムモデルに文字だけで聞く(画像は送らない)。
   聞けなければ GUIDE_CAPTURE_UNKNOWN(既定は撮らない)

一覧は「プロセス名と完全一致」か「タイトルに含まれる」で当てる(大文字小文字は区別しない)。
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, cast

import json_repair

from guide.head.client import Completion, Messages
from guide.statedb import StateDB

log = logging.getLogger("guide.observe.policy")

PRIVATE_PROCESSES = frozenset(
    {
        # パスワード管理
        "1password.exe",
        "keepass.exe",
        "keepassxc.exe",
        "bitwarden.exe",
        # メール・チャット・SNS
        "outlook.exe",
        "olk.exe",
        "hxoutlook.exe",
        "thunderbird.exe",
        "line.exe",
        "slack.exe",
        "discord.exe",
        "teams.exe",
        "ms-teams.exe",
        "telegram.exe",
        "signal.exe",
        "whatsapp.exe",
        "zoom.exe",
        # 端末・エディタ(鍵やトークンが写りやすい)
        "windowsterminal.exe",
        "cmd.exe",
        "powershell.exe",
        "pwsh.exe",
        "conhost.exe",
        "code.exe",
        "notepad.exe",
        # 認証・システム
        "credentialuibroker.exe",
        "consent.exe",
        "lockapp.exe",
        "logonui.exe",
    }
)

PRIVATE_TITLE_WORDS = (
    "password",
    "パスワード",
    "sign in",
    "ログイン",
    "サインイン",
    "gmail",
    "outlook",
    "受信トレイ",
    "inbox",
    "メール",
    "銀行",
    "bank",
    "カード",
    "決済",
    "checkout",
    "口座",
    "マイナンバー",
    "1password",
    "bitwarden",
    "discord",
    "slack",
    "chatgpt",
    "claude",
)

SELF_TITLES = ("guide nerve dashboard",)
"""神経のダッシュボード。撮っても目の様子が映るだけなので撮らない。"""

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def redact(title: str) -> str:
    """タイトルのメールアドレスを伏せる。システムモデル(クラウド)に送る前と、判定を覚える前に使う。"""
    return _EMAIL_RE.sub("<メール>", title)


POLICY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "allow": {"type": "boolean"},
        "reason": {"type": "string"},
        "game": {"type": ["string", "null"]},
    },
    "required": ["allow", "reason", "game"],
    "additionalProperties": False,
}

POLICY_PROMPT = """\
あなたはゲームの相棒AIの「撮影の可否」係。プレイヤーのPCで一番手前にあるウィンドウの
タイトルとプロセス名だけを見て、その画面を撮ってAI(クラウドの画像認識)に見せてよいかを決める。

撮ってよい: ゲーム、ゲームのランチャー、攻略サイト・Wiki・攻略動画など遊びに関係する画面。
撮らない: メール、チャット、SNSのDM、銀行・買い物・決済、パスワード、ログイン画面、仕事の文書、
ターミナルやエディタ、個人的な写真や書類など、個人情報や秘密が写りうる画面。
迷ったら撮らない。

あわせて、このウィンドウがどのゲームに関係するかを game に答える。ランチャー、アップデート画面、
ゲーム本体、そのゲームの攻略サイトなど、同じゲームに関係するものは同じ名前にする。
「これまでに出てきたゲーム」に同じゲームがあれば、その名前をそのまま使う。
ゲームに関係しなければ null。

JSONで答える: {"allow": true か false, "reason": "短い理由", "game": "ゲーム名" か null}
"""


class Asker(Protocol):
    model: str

    async def ask(
        self,
        messages: Messages,
        images: Sequence[str] = (),
        schema: Mapping[str, Any] | None = None,
        schema_name: str = "reply",
    ) -> Completion: ...


@dataclass(frozen=True)
class Decision:
    allow: bool | None
    """None ならまだ決まっていない(システムモデルに聞く)。"""
    reason: str
    by: str
    """rule / user / memory / model / default"""
    game: str | None = None
    """どのゲームに関係するウィンドウか(システムモデルが名付ける)。観察係の記憶と、
    状態ストアの「ゲームごとの様子」をこの名前で分ける。ランチャーと本体も同じ名前になる。"""


def window_key(window: Mapping[str, Any]) -> str:
    """判定を覚えておく単位。プロセス名とタイトル(数字は#にまとめる)。

    タイトルの時計やFPSの数字が変わるたびに聞き直さないよう、数字は同じものとみなす。
    """
    process = str(window.get("process") or "").lower()
    title = re.sub(r"\d+", "#", redact(str(window.get("title") or ""))).strip()
    return f"{process}|{title}"


def _split(text: str | None) -> tuple[str, ...]:
    if not text:
        return ()
    return tuple(p.strip().lower() for p in text.split(",") if p.strip())


def _hit(entries: Iterable[str], process: str, title: str) -> str | None:
    for e in entries:
        if e == process or e in title:
            return e
    return None


class CapturePolicy:
    def __init__(
        self,
        *,
        allow: Iterable[str] = (),
        deny: Iterable[str] = (),
        unknown_allows: bool = False,
        db: StateDB | None = None,
        model: Asker | None = None,
    ) -> None:
        self.allow = tuple(a.lower() for a in allow)
        self.deny = tuple(d.lower() for d in deny)
        self.unknown_allows = unknown_allows
        self.db = db
        self.model = model
        self._memory: dict[str, Decision] = {}
        self.sensed_games: set[str] = set()
        """Modやログが名乗ったゲーム名。システムモデルに同じ名前を使わせ、記憶を同じ箱にする。"""

    @classmethod
    def from_env(
        cls, env: Mapping[str, str], *, db: StateDB | None = None, model: Asker | None = None
    ) -> CapturePolicy:
        """GUIDE_CAPTURE_ALLOW / GUIDE_CAPTURE_DENY(カンマ区切り)、GUIDE_CAPTURE_UNKNOWN。"""
        return cls(
            allow=_split(env.get("GUIDE_CAPTURE_ALLOW")),
            deny=_split(env.get("GUIDE_CAPTURE_DENY")),
            unknown_allows=(env.get("GUIDE_CAPTURE_UNKNOWN") or "deny").lower() == "allow",
            db=db,
            model=model,
        )

    def decide(self, window: Mapping[str, Any]) -> Decision:
        """すぐ決められるなら決める。システムモデルに聞くべきなら allow=None を返す。"""
        process = str(window.get("process") or "").lower()
        title = str(window.get("title") or "").lower()
        if not process and not title:
            return Decision(False, "ウィンドウが分からない", "rule")
        if hit := _hit(self.deny, process, title):
            return Decision(False, f"撮らない一覧にある({hit})", "user")
        allowed = _hit(self.allow, process, title)
        if not allowed and (d := self._private(process, title)):
            return d
        key = window_key(window)
        remembered = self._remembered(key)
        if allowed:
            # 撮るかは自分で決めた一覧のとおり。どのゲームかだけはシステムモデルに名付けてもらう
            user = Decision(True, f"撮る一覧にある({allowed})", "user")
            if remembered is not None and remembered.game is not None:
                return Decision(True, user.reason, "user", remembered.game)
            if self.model is not None:
                return Decision(None, "どのゲームかをシステムモデルに聞く", "model")
            return user
        if remembered is not None:
            return remembered
        if self.model is not None:
            return Decision(None, "システムモデルに聞く", "model")
        return self._default()

    def _private(self, process: str, title: str) -> Decision | None:
        for w in SELF_TITLES:
            if w in title:
                return Decision(False, "神経のダッシュボード", "rule")
        if process in PRIVATE_PROCESSES:
            return Decision(False, f"私的なアプリ({process})", "rule")
        for w in PRIVATE_TITLE_WORDS:
            if w in title:
                return Decision(False, f"タイトルに「{w}」", "rule")
        return None

    def _remembered(self, key: str) -> Decision | None:
        if key in self._memory:
            return self._memory[key]
        if self.db is not None and (row := self.db.capture_decision(key)) is not None:
            allow, reason, _, game = row
            if allow and game is None and self.model is not None:
                # ゲーム名を覚える前の古い記録。名前を付けてもらうため聞き直す
                return None
            d = Decision(allow, reason, "memory", game or None)
            self._memory[key] = d
            return d
        return None

    def known_games(self) -> list[str]:
        """これまでに名付けたゲーム。システムモデルに同じ名前を使わせるために見せる。"""
        names = {d.game for d in self._memory.values() if d.game} | self.sensed_games
        if self.db is not None:
            names |= set(self.db.capture_games())
        return sorted(names)

    def _default(self) -> Decision:
        if self.unknown_allows:
            return Decision(True, "知らない画面(GUIDE_CAPTURE_UNKNOWN=allow)", "default")
        return Decision(False, "知らない画面は撮らない", "default")

    async def ask(self, window: Mapping[str, Any]) -> Decision:
        """システムモデルに文字だけで聞いて覚える。失敗したら既定に従う(覚えない)。"""
        if self.model is None:
            return self._default()
        text = json.dumps(
            {
                "title": redact(str(window.get("title") or "")),
                "process": window.get("process"),
                "これまでに出てきたゲーム": self.known_games(),
            },
            ensure_ascii=False,
        )
        try:
            c = await self.model.ask(
                [
                    {"role": "system", "content": POLICY_PROMPT},
                    {"role": "user", "content": text},
                ],
                schema=POLICY_SCHEMA,
                schema_name="capture_policy",
            )
            raw: Any = json_repair.loads(c.text)
            if not isinstance(raw, dict):
                raise ValueError(f"unexpected answer: {c.text[:200]}")
            data = cast(dict[str, Any], raw)
            if not isinstance(data.get("allow"), bool):
                raise ValueError(f"unexpected answer: {c.text[:200]}")
            game = str(data["game"]).strip() if data.get("game") else None
            d = Decision(bool(data["allow"]), str(data.get("reason") or ""), "model", game or None)
            process = str(window.get("process") or "").lower()
            title = str(window.get("title") or "").lower()
            if hit := _hit(self.allow, process, title):
                d = Decision(True, f"撮る一覧にある({hit})", "user", d.game)  # 自分の一覧が勝つ
        except Exception as e:
            log.warning("capture policy model failed: %r", e)
            process = str(window.get("process") or "").lower()
            if hit := _hit(self.allow, process, str(window.get("title") or "").lower()):
                return Decision(True, f"撮る一覧にある({hit})", "user")
            return self._default()
        self.remember(window, d)
        return d

    def remember(self, window: Mapping[str, Any], d: Decision) -> None:
        key = window_key(window)
        self._memory[key] = d
        if self.db is not None and d.allow is not None:
            self.db.remember_capture(key, d.allow, d.reason, d.by, d.game)
