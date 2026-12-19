"""Minecraft(NeoForge / バニラ)のクライアントログ latest.log を読む。

目(ゲームPC)側で ``MinecraftLogParser`` が1行ずつ game.log の payload に変え、
神経側で ``MinecraftRules`` が状態ストア(facts / progress)に当てる。

ログから分かるのは、ログインしたユーザー名・バージョン・ワールド名・接続先サーバー・
チャット・参加/退出・死亡・進捗(実績)まで。座標や体力、インベントリ、Mekanismの機械の
状態はログに出ないので、クライアントMod(mods/minecraft-neoforge)が同じ game.log の形で送る。
Modだけが送る kind(mod.hello / player.state / screen.open / screen.close)も
ここで状態ストアに当てる。

チャット欄の文はゲームの言語設定で変わる。英語と日本語の形だけ見分ける。それ以外の言語や
見分けられない文は kind=system として本文だけ渡す(頭は本文を読めるので、それで足りる)。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, cast

from guide.games.base import Reduced
from guide.state import StateStore

GAME_ID = "minecraft"

# [15:13:58] [Render thread/INFO]: msg                                 (バニラ)
# [18Dec2026 15:13:58.123] [Render thread/INFO] [minecraft/ChatComponent]: msg  (NeoForge)
_LINE_RE = re.compile(
    r"^\[(?P<time>[^\]]+)\] \[(?P<thread>[^\]]+?)/(?P<level>[A-Z]+)\]"
    r"(?: \[(?P<logger>[^\]]*)\])?: (?P<msg>.*)$"
)
_CHAT_RE = re.compile(r"^(?:\[[^\]]+\] )?\[CHAT\] (?P<text>.*)$")
_PLAYER_CHAT_RE = re.compile(r"^<(?P<player>[^>]+)> (?P<text>.*)$")
_NAME = r"(?P<player>[A-Za-z0-9_]{1,16})"
_SECTION_RE = re.compile(r"§.")

_JOINED = [
    re.compile(rf"^{_NAME} joined the game$"),
    re.compile(rf"^{_NAME}がゲームに参加しました$"),
]
_LEFT = [
    re.compile(rf"^{_NAME} left the game$"),
    re.compile(rf"^{_NAME}がゲームを退出しました$"),
]
_ADVANCEMENT = [
    (re.compile(rf"^{_NAME} has made the advancement \[(?P<title>.+)\]$"), "task"),
    (re.compile(rf"^{_NAME} has reached the goal \[(?P<title>.+)\]$"), "goal"),
    (re.compile(rf"^{_NAME} has completed the challenge \[(?P<title>.+)\]$"), "challenge"),
    (re.compile(rf"^{_NAME}が進捗\[(?P<title>.+)\]を達成しました$"), "task"),
    (re.compile(rf"^{_NAME}が目標\[(?P<title>.+)\]を達成しました$"), "goal"),
    (re.compile(rf"^{_NAME}が挑戦\[(?P<title>.+)\]を完了しました$"), "challenge"),
]
# 英語の死亡メッセージは「名前 + 動詞」で始まる。
# 日本語は「名前は〜た」の形(〜に殺された、溺死した等)
_DEATH_EN = re.compile(
    rf"^{_NAME} (?:was |were |drowned|died|blew up|burned|burnt|fell |hit the ground|"
    r"experienced kinetic|froze to death|starved|suffocated|tried to swim|discovered the floor|"
    r"walked into|went up in flames|went off with|withered away|didn't want to live|"
    r"left the confines|was killed|got finished)"
)
_DEATH_JA = re.compile(rf"^{_NAME}は.+た$")

_SETTING_USER = re.compile(r"^Setting user: (?P<player>\S+)")
_INTEGRATED = re.compile(r"^Starting integrated minecraft server version (?P<version>\S+)")
_DEDICATED = re.compile(r"^Starting minecraft server version (?P<version>\S+)")
_PREPARING = re.compile(r'^Preparing level "(?P<world>.*)"$')
_CONNECTING = re.compile(r"^Connecting to (?P<host>[^,]+), (?P<port>\d+)")
_STOPPING = re.compile(r"^Stopping server$")


@dataclass(frozen=True)
class LogLine:
    time: str
    thread: str
    level: str
    logger: str
    message: str


def split_line(line: str) -> LogLine | None:
    m = _LINE_RE.match(line.rstrip("\r\n"))
    if m is None:
        return None
    return LogLine(
        time=m["time"],
        thread=m["thread"],
        level=m["level"],
        logger=m["logger"] or "",
        message=_SECTION_RE.sub("", m["msg"]),
    )


class MinecraftLogParser:
    """latest.log を1行ずつ読み、game.log の payload(kind / data / text)に変える。

    ユーザー名は ``Setting user:`` の行で覚える(同じログの先頭に出る)。関係ない行は None。
    """

    def __init__(self, player: str | None = None) -> None:
        self.player = player

    def feed(self, line: str) -> dict[str, Any] | None:
        ll = split_line(line)
        if ll is None:
            return None
        msg = ll.message
        if (m := _CHAT_RE.match(msg)) is not None:
            return self._chat(m["text"], ll)
        if "Server thread" in ll.thread:
            return self._server(msg, ll)
        if (m := _SETTING_USER.match(msg)) is not None:
            self.player = m["player"]
            return _ev("session.user", ll, f"{self.player} でログイン", player=self.player)
        if (m := _CONNECTING.match(msg)) is not None:
            return _ev(
                "server.connect",
                ll,
                f"{m['host']}:{m['port']} に接続",
                host=m["host"],
                port=int(m["port"]),
            )
        return None

    def _server(self, msg: str, ll: LogLine) -> dict[str, Any] | None:
        # 内蔵サーバーのチャット(死亡・進捗)はクライアントの [CHAT] と二重になるので拾わない
        if (m := _INTEGRATED.match(msg) or _DEDICATED.match(msg)) is not None:
            return _ev("world.starting", ll, f"Minecraft {m['version']}", version=m["version"])
        if (m := _PREPARING.match(msg)) is not None:
            return _ev("world.load", ll, f"ワールド「{m['world']}」を読み込み", world=m["world"])
        if _STOPPING.match(msg):
            return _ev("world.stop", ll, "ワールドを閉じた")
        return None

    def _chat(self, text: str, ll: LogLine) -> dict[str, Any]:
        if (m := _PLAYER_CHAT_RE.match(text)) is not None:
            return _ev("chat", ll, text, player=m["player"], message=m["text"])
        for pat in _JOINED:
            if (m := pat.match(text)) is not None:
                return _ev("player.joined", ll, text, player=m["player"])
        for pat in _LEFT:
            if (m := pat.match(text)) is not None:
                return _ev("player.left", ll, text, player=m["player"])
        for pat, category in _ADVANCEMENT:
            if (m := pat.match(text)) is not None:
                return _ev(
                    "advancement",
                    ll,
                    text,
                    player=m["player"],
                    title=m["title"],
                    category=category,
                )
        if (m := _DEATH_EN.match(text) or _DEATH_JA.match(text)) is not None:
            return _ev("death", ll, text, player=m["player"], message=text)
        return _ev("system", ll, text)


def _ev(kind: str, ll: LogLine, text: str, **data: Any) -> dict[str, Any]:
    return {"kind": kind, "text": text, "data": data, "log_time": ll.time}


# ---- 神経側: 状態ストアへの当て方 ------------------------------------------

ADVANCEMENT_KEEP = 30
NOTABLE = frozenset({"death", "advancement", "player.joined"})
"""頭が自分から話すきっかけにする kind。それ以外は状態ストアに入れるだけ。"""


class MinecraftRules:
    display_name: str | None = "Minecraft"

    def reduce(self, store: StateStore, payload: dict[str, Any]) -> Reduced:
        kind = str(payload.get("kind", "system"))
        raw_data = payload.get("data")
        data = cast(dict[str, Any], raw_data) if isinstance(raw_data, dict) else {}
        text = str(payload.get("text") or kind)
        me = store.facts.get("player")
        facts: dict[str, Any] = {}
        progress: dict[str, Any] = {}
        notable = kind in NOTABLE
        quiet = False
        match kind:
            case "session.user":
                facts["player"] = data.get("player")
            case "world.starting":
                facts["version"] = data.get("version")
                facts["server"] = None
            case "world.load":
                facts["world"] = data.get("world")
            case "server.connect":
                facts["server"] = f"{data.get('host')}:{data.get('port')}"
                facts["world"] = None
            case "player.joined":
                # 自分の参加だけ挨拶のきっかけにする(マルチで他人が来るたびに話さない)
                notable = me is None or data.get("player") == me
                if notable:
                    facts["in_world"] = True
            case "world.stop":
                facts["in_world"] = False
                # ワールドを出るときの読み込み画面が残らないように(Modの screen.open)
                facts["screen"] = None
            case "player.left":
                if data.get("player") == me:
                    facts["in_world"] = False
            case "death":
                if me is not None and data.get("player") != me:
                    notable = False
                else:
                    progress["deaths"] = int(store.progress.get("deaths", 0)) + 1
                    progress["last_death"] = data.get("message") or text
            case "advancement":
                if me is not None and data.get("player") != me:
                    notable = False
                else:
                    done = list(store.progress.get("advancements", []))
                    title = data.get("title")
                    if title in done:
                        notable = False
                    else:
                        done.append(title)
                        progress["advancements"] = done[-ADVANCEMENT_KEEP:]
            # ---- ここから下はクライアントMod(mods/minecraft-neoforge)だけが送る kind ----
            case "mod.hello":
                facts["version"] = data.get("version")
            case "player.state":
                quiet = True
                facts.update(_player_facts(data))
            case "screen.open":
                quiet = True
                facts["screen"] = _screen_name(data)
            case "screen.close":
                quiet = True
                facts["screen"] = None
            case "advancement.chat" | "overlay" | "look.request":
                # 正解の記録にだけ書く kind と、「見て」の合図(観察の結果のほうを出来事に残す)
                quiet = True
            case _:
                pass
        update: dict[str, Any] = {}
        if facts:
            update["facts"] = facts
        if progress:
            update["progress"] = progress
        return Reduced(update=update, notable=notable and not quiet, summary=text, quiet=quiet)


_PLAYER_FACT_KEYS = (
    "dimension",
    "biome",
    "health",
    "max_health",
    "food",
    "xp_level",
    "gamemode",
    "held",
    "looking_at",
)


def _player_facts(data: dict[str, Any]) -> dict[str, Any]:
    """Modの player.state のうち、頭に見せる分だけを facts にする(持ち物の一覧などは入れない)。"""
    facts: dict[str, Any] = {k: data.get(k) for k in _PLAYER_FACT_KEYS}
    pos = data.get("pos")
    if isinstance(pos, dict):
        p = cast(dict[str, Any], pos)
        facts["pos"] = [p.get("x"), p.get("y"), p.get("z")]
    return facts


def _screen_name(data: dict[str, Any]) -> str | None:
    """開いた画面の名前。コンテナならメニューのID(mekanism:... など)、それ以外はクラス名の末尾。"""
    menu = data.get("menu")
    if isinstance(menu, str):
        return menu
    cls = str(data.get("class") or "")
    if not cls or cls == "none":
        return None
    return cls.rsplit(".", 1)[-1]
