"""セッション: 受信箱 + ターン制御(状態機械)+ 命令の実行。

1セッションに1つの受信箱(asyncio.Queue)を持ち、そのセッション宛てのイベントは1つのタスクが
順番に処理する。ロックなしで状態の整合が取れる。頭の呼び出しや外部の待ちは別タスクで動かし、
終わったら結果をハブ経由で受信箱に戻す(だからJSONLの記録に全部残り、再生テストに使える)。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, cast

from guide.ear.audio import audio_format
from guide.ear.stt import SttConfig, SttError, Transcriber
from guide.games import declared, rules_for, same_game
from guide.head import Head, PromptLayers, build_messages, parse_head_output
from guide.head.client import Completion
from guide.head.output import Parsed, SystemRepair
from guide.hub.core import Hub
from guide.hub.plugins import PluginInfo, ToolSpec, component_of
from guide.observe import (
    Asker,
    Budget,
    CapturePolicy,
    Decision,
    Observer,
    app_of,
    frame_window_key,
    is_news,
    window_key,
)
from guide.observe.observer import OBSERVER_SOURCE
from guide.pace import SET_OBSERVE_MODE, SET_OBSERVE_MODE_TOOL, Pace, PaceConfig, PaceError
from guide.protocol import Envelope, EventType
from guide.protocol.tools import READ_SCREEN
from guide.state import GameEventNote, StateStore
from guide.statedb import StateDB
from guide.turn import (
    ApplyStateUpdate,
    CancelHead,
    Command,
    FinalizeStt,
    GameEvent,
    GatherDue,
    HeadReply,
    Input,
    Interrupt,
    InvokeHead,
    Phase,
    RequestRead,
    ResultArrived,
    RunTools,
    ScreenClassified,
    Speak,
    SpeechEnd,
    SpeechStart,
    SttFinal,
    TtsDone,
    TurnConfig,
    TurnState,
    WaitGather,
    step,
)
from guide.watch import TOOLS as WATCH_TOOLS
from guide.watch import UNWATCH, WATCH, Watch, WatchError, current_values

log = logging.getLogger(__name__)

NERVE_SOURCE = "nerve@hub"
MOUTH = "mouth"
SEER = "seer"
"""よく見える目のコンポーネント名。"""
SCREEN_EYE = "eye-screen"
"""画面の目のコンポーネント名(guide-eye-screen)。"""
GAME_MOD = "mod"
"""ゲーム内のMod(Minecraft の guide_sense)。返事をゲームのチャット欄に出す。"""
LOOK_REQUEST = "look.request"
"""「今の画面を見て」の game.log の kind。"""
MANUAL = "manual"
"""頼まれて撮ったフレームの reason。"""
PLUGIN_WINDOW = "plugin:"
"""プラグインの目のフレームに付ける window.key の頭。"""
HEAD_IMAGE_MAX_AGE_SEC = 60.0
"""頭に見せる画像は、撮ってからこの秒数のうちに頭を呼んだときだけ添える。"""
HEAD_IMAGES = 2
"""1回の頭の呼び出しに添える画像の数の上限。"""
FRAMES_KEPT = 6
"""観察係の答えが来たときに頭へ回せるよう、最近のフレームの画像をいくつ覚えておくか。"""
READ_TIMEOUT_SEC = 90.0
"""頭の read_screen に、この秒数たっても観察係の答えが無ければ失敗として返す。"""
HEAD_TIMEOUT_SEC = 60.0
"""頭の1回の呼び出し(壊れた出力の修復も含む)の上限。
OpenRouter は待つあいだ空白を送り続けることがあり、HTTPの読み取りタイムアウトでは切れない。
切れないと思考のまま戻らなくなるので、全体に上限をかける。"""
HINT_EVENTS = 5
UNSPOKEN_REPLAY_SEC = 60.0
"""口が無くて読めなかった返事を、口がつなぎ直したら読み直す猶予(秒)。"""
HINT_EVENTS_WITHIN_SEC = 120.0
"""観察係に添える、Modやログの最近の出来事(何件、何秒前まで)。"""
STT_SOURCE = "stt@hub"
"""神経が聞き取った文字(stt.final)の source。"""
MIN_SPEECH_SEC = 0.3
"""これより短く押しただけなら、聞き取りに回さない(押し間違い)。"""


def to_input(env: Envelope, now: float) -> Input | None:
    """封筒をターン制御の入力に変える。ターン制御に関係ないイベントは None。"""
    p = env.payload
    match env.type:
        case "ptt.down":
            return SpeechStart(origin="ptt")
        case "ptt.up":
            return SpeechEnd()
        case "stt.final":
            return SttFinal(text=str(p.get("text", "")))
        case "head.reply":
            return HeadReply(
                invocation_id=int(p.get("invocation_id", -1)),
                speak=bool(p.get("speak", False)),
                message=str(p.get("message", "")),
                tool_calls=tuple(p.get("tool_calls") or ()),
                state_update=dict(p.get("state_update") or {}),
            )
        case "tts.done":
            return TtsDone(
                utterance_id=int(p.get("utterance_id", -1)),
                interrupted=bool(p.get("interrupted", False)),
            )
        case "read.result":
            return ResultArrived(correlation_id=env.correlation_id or env.id, data=dict(p))
        case "tool.result":
            return ResultArrived(correlation_id=env.correlation_id or env.id, data=dict(p))
        case "game.log":
            return GameEvent(kind=str(p.get("kind", "log")), now=now, data=dict(p))
        case "screen.observed":
            keys = ("activity", "summary", "game", "details")
            data = {k: p.get(k) for k in keys}
            if p.get("reason") == "manual":
                data["requested"] = True  # プレイヤーが「見て」と頼んだ画面
            return GameEvent(kind="screen", now=now, data=data)
        case "turn.gather":
            return GatherDue()
        case "watch.fired":
            # 頼まれた見張りが満たされた。プレイヤーに約束したことなので必ず伝える(promised)
            data = {k: p.get(k) for k in ("watch_id", "asked", "condition", "values", "repeat")}
            return GameEvent(kind="watch", now=now, data={**data, "promised": True})
        case "screen.classified":
            return ScreenClassified(
                scene=str(p.get("scene", "")),
                frame_ref=str(p.get("frame_ref", "")),
                auto_read=bool(p.get("auto_read", False)),
            )
        case _:
            return None


def plugin_window(plugin: PluginInfo) -> dict[str, Any]:
    """プラグインの目を、観察係から見て1つのウィンドウのように見せる。"""
    return {
        "key": PLUGIN_WINDOW + plugin.component,
        "title": plugin.eye or plugin.name,
        "process": plugin.component,
    }


BUILTIN_TOOLS = tuple(
    ToolSpec(str(t["name"]), str(t["description"]), dict(t["parameters"])) for t in WATCH_TOOLS
)
"""神経が自分で持つツール(見張り)。"""
PACE_TOOL = ToolSpec(
    SET_OBSERVE_MODE,
    str(SET_OBSERVE_MODE_TOOL["description"]),
    dict(SET_OBSERVE_MODE_TOOL["parameters"]),
)
"""観察の頻度の切り替え(pace を渡したセッションだけ)。"""


_OWN_FACTS = frozenset({"foreground", "foreground_game", "observed", "sensed"})
"""神経が自分で書く facts。それ以外は前の版でModやログが直に facts へ書いた値。"""


def _move_sensed_facts(store: StateStore) -> None:
    """前の版の状態(Modの値が facts に直にある)を、facts.sensed[ゲーム名] の形に直す。"""
    if store.game is None or "sensed" in store.facts:
        return
    rules = rules_for(store.game)
    if rules.display_name is None:
        return
    old = {k: v for k, v in store.facts.items() if k not in _OWN_FACTS}
    if not old:
        return
    for k in old:
        del store.facts[k]
    store.facts["sensed"] = {rules.display_name: old}


@dataclass
class _Read:
    """頭の read_screen で、観察係の答えを待っているもの。"""

    call: Envelope
    question: str
    timer: asyncio.Task[None]


class Session:
    def __init__(
        self,
        session_id: str,
        hub: Hub,
        head: Head,
        *,
        system_repair: SystemRepair | None = None,
        layers: PromptLayers | None = None,
        game: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        db: StateDB | None = None,
        policy: CapturePolicy | None = None,
        observer_model: Asker | None = None,
        budget: Budget | None = None,
        turn: TurnConfig | None = None,
        observer_hints: bool = True,
        read_timeout: float = READ_TIMEOUT_SEC,
        head_timeout: float = HEAD_TIMEOUT_SEC,
        pace: PaceConfig | None = None,
        stt: Transcriber | None = None,
        stt_config: SttConfig | None = None,
    ) -> None:
        self.session_id = session_id
        self.hub = hub
        self.head = head
        self.system_repair = system_repair
        self.layers = layers or PromptLayers()
        self.clock = clock
        self.state = TurnState(config=turn or TurnConfig())
        self.db = db
        loaded = db.load(session_id) if db is not None else None
        self.store = loaded if loaded is not None else StateStore(game=game)
        if loaded is not None:
            _move_sensed_facts(self.store)
        self._dirty = False
        self.inbox: asyncio.Queue[Envelope] = asyncio.Queue()
        self._head_task: asyncio.Task[None] | None = None
        self._head_trigger: Envelope | None = None
        self._last: Envelope | None = None  # 最後に処理した封筒(trace をつなぐのに使う)
        self._task: asyncio.Task[None] | None = None
        # 画面: 撮ってよいかの判定と観察係
        self.policy = policy or CapturePolicy(db=db)
        self.observer: Observer | None = None
        if observer_model is not None:
            self.observer = Observer(observer_model, budget or Budget(), hub.publish)
        self.window: dict[str, Any] | None = None
        """目が今見ている手前のウィンドウ(key, title, process, allow)。"""
        self._asking: set[asyncio.Task[None]] = set()
        self.observer_hints = observer_hints
        """観察係にModやログの値を見せるか。観察係だけの精度を測るときは切る。"""
        self._timers: set[asyncio.Task[None]] = set()
        self.read_timeout = read_timeout
        self.head_timeout = head_timeout
        self._reads: dict[str, _Read] = {}
        self._unspoken: tuple[float, int, str, Envelope] | None = None
        """口が無くて文字だけで返した最後の返事(時刻, 発話, 文, きっかけ)。
        すぐ口がつなぎ直したら読み直す(スマホのページが裏で切れていた等)。"""
        self._frame_images: dict[str, str] = {}
        """最近のフレームの id → 画像。観察係が「頭に見せたほうがよい」と言ったら頭に回す。"""
        self._head_images: list[tuple[float, str, str]] = []
        """次に頭を呼ぶときに添える画像(撮った時刻、なぜ見せるか、画像)。"""
        """頭の read_screen で目に頼んで、観察係の答えを待っているもの(tool.call の id ごと)。"""
        self.game_names: dict[str, str] = {}
        """プラグインが名乗ったゲームIDと人向けの名前。プラグインが切れても名前を変えないよう覚えておく。"""
        self.pace = Pace(pace) if pace is not None else None
        """観察の頻度(低/高)。None なら切り替えない(観察係は予算の許すかぎり見る)。"""
        self._apply_pace()
        self.stt = stt
        """声を文字にする係。None なら耳から音が届いても聞き取れない(そう伝える)。"""
        self.stt_config = stt_config or SttConfig()
        self._listening_down: str | None = None
        """いま聞いている、音つきの ptt.down の id(ハブのクリップの名前)。"""
        self._stt_task: asyncio.Task[None] | None = None

    # ---- 起動と停止 ------------------------------------------------------

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name=f"session:{self.session_id}")

    async def aclose(self) -> None:
        if self.observer is not None:
            await self.observer.aclose()
        reads = [r.timer for r in self._reads.values()]
        tasks = (*self._timers, *self._asking, *reads, self._stt_task, self._head_task, self._task)
        for t in tasks:
            if t is not None:
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await t

    async def wait_idle(self) -> None:
        """受信箱が空になり、頭の呼び出しも終わるまで待つ(テスト用)。"""
        while True:
            await self.inbox.join()
            task = self._head_task
            if task is not None and not task.done():
                with contextlib.suppress(asyncio.CancelledError):
                    await task
                continue
            if self._asking or self._timers:
                await asyncio.gather(*self._asking, *self._timers, return_exceptions=True)
                continue
            if self.observer is not None and self.observer.busy:
                await self.observer.wait_idle()
                continue
            if self.inbox.empty():
                return

    # ---- 受信箱 ----------------------------------------------------------

    async def _run(self) -> None:
        while True:
            env = await self.inbox.get()
            try:
                await self.handle(env)
            except Exception:
                log.exception("session %s failed to handle %s", self.session_id, env.type)
            finally:
                self.inbox.task_done()

    async def handle(self, env: Envelope) -> None:
        try:
            await self._handle(env)
            await self._check_watches(env)
        finally:
            self._flush()

    async def _handle(self, env: Envelope) -> None:
        if self.pace is not None and (expired := self.pace.expire(self.clock())) is not None:
            self._apply_pace()
            await self.hub.publish(env.child("pace.changed", NERVE_SOURCE, payload=expired))
        if env.game and self.store.game is None:
            self.store.game = env.game
            self._dirty = True
        if env.type == "game.log" and env.payload.get("kind") == LOOK_REQUEST:
            await self._look_request(env)
        if env.type == "game.log" and not await self._game_log(env):
            return
        match env.type:
            case "window.focus":
                await self._window_focus(env)
                return
            case "capture.permit":
                if env.source == NERVE_SOURCE:  # システムモデルに聞いた答え
                    await self._apply_permit(env, env.payload)
                return
            case "screen.frame":
                self._frame(env)
                return
            case "screen.observed":
                if not await self._observed(env):
                    return
            case "ptt.down":
                # 話し始めた。前の聞き取りが残っていれば捨てる(新しい発話が勝つ)
                if self._stt_task is not None:
                    self._stt_task.cancel()
                    self._stt_task = None
                rate = audio_format(env.payload)
                self._listening_down = env.id if rate is not None else None
            case "tool.result":
                # 目が「撮れない」と自分で返した read_screen なら、もう観察係の答えは待たない
                read = self._reads.pop(env.correlation_id or "", None)
                if read is not None:
                    read.timer.cancel()
            case _:
                pass
        inp = to_input(env, self.clock())
        if inp is None:
            return
        self._last = env
        prev = self.state.phase
        self.state, cmds = step(self.state, inp)
        self._emit_turn(prev, env, cmds)
        for cmd in cmds:
            await self._execute(cmd, env)

    # ---- ゲームのログ ----------------------------------------------------

    async def _game_log(self, env: Envelope) -> bool:
        """game.log を状態ストアに当てて記録する。ターン制御に渡すべきなら True。

        Modやログが読んだ値は facts.sensed[ゲーム名] に入れる。ゲーム名は規則が名乗る名前
        (Minecraft など)で、観察係の記憶(facts.observed)と名寄せして頭に並べて見せる。
        """
        game_id = env.game or self.store.game
        rules = rules_for(game_id)
        name = rules.display_name or self._game_name(game_id) or game_id or "game"
        self.policy.sensed_games.add(name)
        sensed = dict(cast(dict[str, Any], self.store.facts.get("sensed") or {}))
        own = dict(cast(dict[str, Any], sensed.get(name) or {}))
        # 規則にはこのゲームの分の facts だけを見せる(進捗は共通)
        view = StateStore(game=game_id, facts=own, progress=self.store.progress)
        reduced = declared(rules.reduce(view, env.payload), env.payload)
        update = dict(reduced.update)
        facts = update.pop("facts", None)
        if isinstance(facts, dict):
            merged = {**own, **cast(dict[str, Any], facts)}
            if merged != own:
                update["facts"] = {"sensed": {**sensed, name: merged}}
        kind = str(env.payload.get("kind", "log"))
        if reduced.quiet:
            changed = self.store.apply(update) if update else {}
            if changed:
                self._dirty = True
                await self._send_mouth(env, "state.changed", changed)
                self._emit_turn(self.state.phase, env, [])
            return False
        db = self.db
        if db is not None and not db.add_event(env, kind, reduced.notable, reduced.summary):
            return False  # 記録済み(再送)なら二度当てない
        self.store.note_event(
            GameEventNote(
                ts=env.ts.isoformat(), kind=kind, text=reduced.summary, notable=reduced.notable
            )
        )
        self._dirty = True
        changed = self.store.apply(update) if update else {}
        if changed:
            await self._send_mouth(env, "state.changed", changed)
        if not reduced.notable:
            self._emit_turn(self.state.phase, env, [])
        return reduced.notable

    async def replay_unspoken(self, component: str) -> bool:
        """口が名乗ったとき、少し前に口が無くて読めなかった返事があれば、その口で読む。

        ターンはもう先に進んでいるので、読み終わりの tts.done はターン制御には効かない
        (発話の番号が今のものと違うので無視される)。
        """
        if self._unspoken is None:
            return False
        at, utt, message, cause = self._unspoken
        self._unspoken = None
        if self.clock() - at > UNSPOKEN_REPLAY_SEC:
            return False
        play = cause.child(
            "tts.play",
            NERVE_SOURCE,
            payload={"utterance_id": utt, "text": message, "replay": True},
        )
        return await self.hub.send_to(component, play)

    @property
    def mouth(self) -> str:
        """声に出す口。mouth を名乗った最後のプラグイン、無ければ名乗らない /ws/mouth。"""
        return self.hub.plugins.mouth() or MOUTH

    def _game_name(self, game_id: str | None) -> str | None:
        if game_id is None:
            return None
        name = self.hub.plugins.game_name(game_id)
        if name is not None:
            self.game_names[game_id] = name
        return self.game_names.get(game_id)

    def sensed_for(self, game: str | None) -> tuple[str, dict[str, Any]] | None:
        """観察係のゲーム名に当たる、Modやログが読んだ値(名前と facts)。"""
        sensed = self.store.facts.get("sensed")
        if not isinstance(sensed, dict):
            return None
        for name, facts in cast(dict[str, Any], sensed).items():
            if isinstance(facts, dict) and same_game(name, game):
                return name, cast(dict[str, Any], facts)
        return None

    def hints_for(self, game: str | None, env: Envelope) -> dict[str, Any] | None:
        """観察係に添える、Modやログが読んだ値と最近の出来事。無ければ None。"""
        if not self.observer_hints:
            return None
        found = self.sensed_for(game)
        if found is None:
            return None
        name, facts = found
        events: list[dict[str, Any]] = []
        for n in self.store.events:
            if n.kind.startswith("screen"):
                continue  # 観察係自身の出来事は「最近の変化」で別に見せている
            try:
                ago = (env.ts - datetime.fromisoformat(n.ts)).total_seconds()
            except ValueError:
                continue
            if 0 <= ago <= HINT_EVENTS_WITHIN_SEC:
                events.append({"ago_sec": round(ago), "kind": n.kind, "text": n.text})
        return {"game": name, "values": facts, "events": events[-HINT_EVENTS:]}

    # ---- 画面(撮ってよいか → 観察係) ----------------------------------------

    async def _window_focus(self, env: Envelope) -> None:
        """目が「手前のウィンドウが変わった」と言ってきた。撮ってよいかを決めて目に返す。"""
        p = env.payload
        eye = env.source.split("@", 1)[0]
        window = {
            "key": str(p.get("key", "")),
            "title": str(p.get("title") or ""),
            "process": str(p.get("process") or ""),
            "eye": eye,
            "allow": None,
        }
        self.window = window
        if self.observer is not None:
            self.observer.forget_window()
        if p.get("none"):
            await self._apply_permit(
                env, self._permit(window, Decision(False, "手前に何も無い", "rule"))
            )
            return
        d = self.policy.decide(window)
        if d.allow is not None:
            await self._apply_permit(env, self._permit(window, d))
            return
        # システムモデルに文字だけで聞く(数秒かかる)。答えは capture.permit で受信箱に戻す
        task = asyncio.create_task(self._ask_policy(env, dict(window)), name="capture-policy")
        self._asking.add(task)
        task.add_done_callback(self._asking.discard)

    async def _ask_policy(self, env: Envelope, window: dict[str, Any]) -> None:
        d = await self.policy.ask(window)
        await self.hub.publish(
            env.child(
                "capture.permit",
                NERVE_SOURCE,
                correlation_id=env.id,
                payload=self._permit(window, d),
            )
        )

    @staticmethod
    def _permit(window: dict[str, Any], d: Decision) -> dict[str, Any]:
        return {
            "key": window["key"],
            "eye": window["eye"],
            "allow": bool(d.allow),
            "reason": d.reason,
            "by": d.by,
            "policy_key": window_key(window),
            "game": d.game,
        }

    async def _apply_permit(self, cause: Envelope, permit: dict[str, Any]) -> None:
        w = self.window
        if w is None or w["key"] != permit.get("key"):
            return  # 聞いているあいだに別のウィンドウに変わった
        w["allow"] = bool(permit.get("allow"))
        # どのゲームの記憶で見るか。名前が無ければプロセス名で分ける
        w["group"] = str(permit.get("game") or "") or w["process"].lower()
        # 手前のウィンドウだけ書き換える。ゲームの様子(activity など)は最後に見たものを残す
        # (ダッシュボードで文字を打つと手前が変わるが、ゲームで起きていたことは変わらない)
        facts: dict[str, Any] = {
            "foreground": f"{w['title']} ({w['process']})" if w["allow"] else "撮らない画面",
            "foreground_game": w["group"] if w["allow"] else None,
        }
        changed = self.store.apply({"facts": facts})
        if changed:
            self._dirty = True
            await self._send_mouth(cause, "state.changed", changed)
        log.info(
            "capture %s: %s (%s)",
            "allowed" if w["allow"] else "denied",
            w["title"],
            permit.get("reason"),
        )
        eye = str(permit.get("eye") or "eye-screen")
        if cause.type == "capture.permit":
            # システムモデルの答え。publish したときに記録済みなので、そのまま目へ転送する
            await self.hub.send_to(eye, cause, record=False)
        else:
            out = cause.child(
                "capture.permit", NERVE_SOURCE, correlation_id=cause.id, payload=permit
            )
            await self.hub.send_to(eye, out)
        self._emit_turn(self.state.phase, cause, [])

    async def _look_request(self, env: Envelope) -> None:
        """プレイヤーが「今の画面を見て」と頼んだ(MinecraftのShift+スクショキーなど)。
        目にその場で1枚撮らせる。変化が無くても撮り、観察係は最優先で見て、結果を必ず頭に渡す。"""
        req = env.child("capture.request", NERVE_SOURCE, correlation_id=env.id, payload={})
        sent = await self.hub.send_to(SCREEN_EYE, req)
        if not sent:
            # PCの画面の目が無ければ、プラグインの目(カメラなど)に頼む
            for eye in self.hub.plugins.eyes():
                sent = await self.hub.send_to(eye.component, req) or sent
        if not sent:
            self.hub.emit(
                {
                    "kind": "note",
                    "session_id": self.session_id,
                    "text": "「見て」と頼まれたが、画面の目がつながっていない",
                }
            )

    def _keep_image(self, env: Envelope) -> None:
        image = env.payload.get("image")
        if not isinstance(image, str):
            return
        self._frame_images[env.id] = image
        while len(self._frame_images) > FRAMES_KEPT:
            del self._frame_images[next(iter(self._frame_images))]

    def _frame(self, env: Envelope) -> None:
        component = component_of(env.source)
        plugin = self.hub.plugins.get(component)
        if component != SCREEN_EYE and plugin is not None and plugin.eye is not None:
            self._plugin_frame(env, plugin)
            return
        w = self.window
        key = frame_window_key(env.payload)
        if w is None or not w["allow"] or w["key"] != key:
            log.warning("dropped a frame of a window that is not allowed: %s", key)
            return
        self._keep_image(env)
        if self.observer is not None:
            group = w.get("group")
            self.observer.offer(
                env, group, self.hints_for(group, env), self._question(env), self._screen_watches()
            )

    def _plugin_frame(self, env: Envelope, plugin: PluginInfo) -> None:
        """プラグインの目(PC以外の画面など)のフレーム。

        つないだ時点で見せてよいと決めたものなので、手前のウィンドウの判定は通さない。
        """
        if self.observer is None:
            return
        self._keep_image(env)
        window = plugin_window(plugin)
        framed = env.model_copy(update={"payload": {**env.payload, "window": window}})
        group = plugin.game_name or plugin.eye
        self.observer.offer(
            framed, group, self.hints_for(group, env), self._question(env), self._screen_watches()
        )

    def _question(self, frame: Envelope) -> str | None:
        """頭の read_screen に答えて撮られたフレームなら、その質問。"""
        read = self._reads.get(frame.correlation_id or "")
        return read.question if read is not None else None

    async def _observed(self, env: Envelope) -> bool:
        """観察係の答えを状態ストアに当てる。頭に声をかけさせるなら True。"""
        p = env.payload
        read = self._reads.pop(str(p.get("requested_by") or ""), None)
        image = self._frame_images.pop(env.correlation_id or "", None)
        if image is not None:
            # 頭が自分の目で見るべき画像: 頭が read_screen で頼んだ / プレイヤーが「見て」と頼んだ /
            # 観察係が「文だけでは伝わらない」と言った
            if read is not None:
                why = f"read_screen で頼んだ画面(質問: {read.question})"
            elif p.get("reason") == MANUAL:
                why = "プレイヤーが「今の画面を見て」と頼んだ画面"
            elif p.get("ok") and p.get("show_head") and p.get("notable"):
                why = f"観察係が「文だけでは伝わりにくい」と添えた画面({p.get('show_head_reason')})"
            else:
                why = ""
            if why:
                self._head_images.append((self.clock(), why, image))
        if read is not None:
            await self._answer_read(env, read)
        if not p.get("ok"):
            self.hub.emit(
                {
                    "kind": "note",
                    "session_id": self.session_id,
                    "text": f"観察係が失敗: {p.get('error')}",
                }
            )
            return False
        w = self.window
        key = frame_window_key(p)
        if key.startswith(PLUGIN_WINDOW):
            if self.hub.plugins.get(key.removeprefix(PLUGIN_WINDOW)) is None:
                return False  # 見ているあいだにプラグインが切れた
        elif w is None or w["key"] != key or not w["allow"]:
            return False  # 見ているあいだに別のウィンドウに変わった
        await self._check_screen_watches(env)
        summary = str(p.get("summary") or "")
        # 頼まれて見たものは、変化が無くても頭に渡す。頭の read_screen の分は答えを結果で渡した
        notable = bool(p.get("notable")) or (p.get("reason") == MANUAL and read is None)
        db = self.db
        if db is not None and not db.add_event(env, "screen", notable, summary):
            return False  # 再送
        group = str(p.get("group") or "") or app_of(p)
        game = group
        if notable or is_news(summary):
            self.store.note_event(
                GameEventNote(
                    ts=env.ts.isoformat(), kind=f"screen:{game}", text=summary, notable=notable
                )
            )
        self._dirty = True
        # ゲーム(アプリ)ごとに最後に見た様子を覚える。2つ3つのゲームを行き来しても混ざらない
        observed = dict(cast(dict[str, Any], self.store.facts.get("observed") or {}))
        observed[group] = {
            "game": p.get("game"),
            "activity": p.get("activity") or None,
            "playing": bool(p.get("playing")),
            "seen_at": env.ts.isoformat(),
            "seen": p.get("details") or {},
        }
        changed = self.store.apply({"facts": {"observed": observed}})
        if changed:
            await self._send_mouth(env, "state.changed", changed)
        if not notable:
            self._emit_turn(self.state.phase, env, [])
        return notable

    def _flush(self) -> None:
        if self._dirty and self.db is not None:
            self.db.save(self.session_id, self.store)
        self._dirty = False

    # ---- 命令の実行 ------------------------------------------------------

    async def _execute(self, cmd: Command, cause: Envelope) -> None:
        match cmd:
            case Interrupt(utterance_id=utt):
                await self._send_mouth(cause, "tts.stop", {"utterance_id": utt})
            case CancelHead():
                if self._head_task is not None:
                    self._head_task.cancel()
                    self._head_task = None
            case FinalizeStt():
                # 耳の音なら聞き取りに回す。文字入力(ダッシュボード)では stt.final が直接来る
                down, self._listening_down = self._listening_down, None
                if down is not None:
                    task = asyncio.create_task(self._transcribe(down, cause), name="stt")
                    self._stt_task = task
                    self._asking.add(task)
                    task.add_done_callback(self._asking.discard)
            case InvokeHead():
                await self._invoke_head(cmd, cause)
            case Speak(utterance_id=utt, message=message):
                self.store.remember("companion", message)
                self._dirty = True
                play = cause.child(
                    "tts.play", NERVE_SOURCE, payload={"utterance_id": utt, "text": message}
                )
                delivered = await self.hub.send_to(self.mouth, play)
                # 返事を表示できるプラグイン(ゲーム内のチャット欄など)にも出す。声は口が出す
                shown = self.hub.plugins.saying()
                if GAME_MOD not in shown and self.hub.plugins.get(GAME_MOD) is None:
                    shown.append(GAME_MOD)  # 名乗る前の版のMinecraft Mod
                recorded = delivered
                for comp in shown:
                    if comp == self.mouth:
                        continue
                    recorded = await self.hub.send_to(comp, play, record=not recorded) or recorded
                self._unspoken = None if delivered else (self.clock(), utt, message, cause)
                if not delivered:
                    # 口がつながっていなければ文字だけで返したことにし、すぐ再生完了にする
                    await self.hub.publish(
                        cause.child(
                            "tts.done",
                            NERVE_SOURCE,
                            payload={"utterance_id": utt, "interrupted": False, "text_only": True},
                        )
                    )
            case RunTools(invocation_id=inv, tool_calls=calls):
                for call in calls:
                    await self._run_tool(inv, call, cause)
            case ApplyStateUpdate(update=update):
                changed = self.store.apply(update)
                if changed:
                    self._dirty = True
                    await self._send_mouth(cause, "state.changed", changed)
                    self._emit_turn(self.state.phase, cause, [])
            case WaitGather(seconds=seconds):
                task = asyncio.create_task(self._gather_later(cause, seconds), name="turn-gather")
                self._timers.add(task)
                task.add_done_callback(self._timers.discard)
            case RequestRead(scene=scene, frame_ref=frame_ref):
                await self.hub.send_to(
                    SEER,
                    cause.child(
                        "read.request",
                        NERVE_SOURCE,
                        payload={"scene": scene, "frame_ref": frame_ref},
                    ),
                )

    async def _transcribe(self, down_id: str, cause: Envelope) -> None:
        """押して話した音を文字にして stt.final を出す。聞き取れなくても必ず出す
        (出さないとターンが確定待ちのまま止まる)。結果は話した耳にも返す(画面に出せるように)。"""
        clip = self.hub.clips.take(down_id)
        if clip is None:
            return  # 音が届かなかった(文字で話しかけた ptt など)
        lang = self.stt_config.lang
        payload: dict[str, Any] = {"text": "", "lang": lang, "audio_sec": round(clip.seconds, 2)}
        if clip.seconds < MIN_SPEECH_SEC:
            payload["skipped"] = "too_short"
        elif self.stt is None:
            payload["error"] = "聞き取りの係(GUIDE_STT)が設定されていません"
        else:
            keyterms = list(self.stt_config.keyterms)
            for name in self.game_names.values():
                if name and name not in keyterms:
                    keyterms.append(name)
            started = time.monotonic()
            try:
                t = await self.stt.transcribe(clip.wav(), lang=lang, keyterms=keyterms)
                payload["text"] = t.text
                payload["model"] = t.model
                if isinstance(t.usage.get("cost"), int | float):
                    payload["cost"] = t.usage["cost"]
            except SttError as e:
                log.warning("聞き取れませんでした: %s", e)
                payload["error"] = str(e)
            except Exception as e:
                log.exception("聞き取りに失敗しました")
                payload["error"] = repr(e)
            payload["latency_ms"] = round((time.monotonic() - started) * 1000)
        final = cause.child("stt.final", STT_SOURCE, payload=payload)
        await self.hub.publish(final)
        await self.hub.send_to(clip.component, final, record=False)

    async def _run_tool(self, inv: int, call: dict[str, Any], cause: Envelope) -> None:
        """ツールを名乗ったプラグインに tool.call を送る。答えは tool.result で受信箱に戻る。

        持ち主のいないツールは、結果を返すと頭が呼ばれ続けかねないので、記録だけして捨てる。
        """
        name = str(call.get("name") or "")
        owner = self.hub.plugins.tool_owner(name)
        args = call.get("arguments")
        req = cause.child(
            "tool.call",
            NERVE_SOURCE,
            payload={
                "name": name,
                "arguments": args if isinstance(args, dict) else {},
                "invocation_id": inv,
            },
        )
        if name == READ_SCREEN:
            await self._read_screen(owner, req)
            return
        if name in (WATCH, UNWATCH):
            await self._watch_tool(req)
            return
        if name == SET_OBSERVE_MODE and self.pace is not None:
            await self._pace_tool(req)
            return
        if owner is not None and await self.hub.send_to(owner, req):
            return
        self.hub.emit(
            {
                "kind": "note",
                "session_id": self.session_id,
                "text": f"持ち主のいないツール呼び出しを捨てました: {name}",
                "invocation_id": inv,
            }
        )

    async def _read_screen(self, owner: str | None, req: Envelope) -> None:
        """頭の read_screen。目に tool.call を送ると、目はその id を付けたフレームを返す。

        観察係が頭の質問つきで見て、答えを tool.result にして返す(_answer_read)。
        目も観察係も無ければ、その場で失敗を返す(頭はプレイヤーに伝えられる)。
        """
        args = cast(dict[str, Any], req.payload["arguments"])
        question = str(args.get("question") or "")
        if self.observer is None:
            await self._read_failed(req, "観察係(画面を見るモデル)が設定されていない")
            return
        if owner is None or not await self.hub.send_to(owner, req):
            await self._read_failed(req, "画面の目がつながっていない")
            return
        # 待ち切りの見張りは wait_idle で待たない(答えが来れば止まる)ので _timers に入れない
        timer = asyncio.create_task(self._read_timeout(req), name="read-screen-timeout")
        self._reads[req.id] = _Read(call=req, question=question, timer=timer)

    async def _read_timeout(self, req: Envelope) -> None:
        await asyncio.sleep(self.read_timeout)
        if self._reads.pop(req.id, None) is not None:
            await self._read_failed(req, "時間内に画面を見られなかった")

    async def _read_failed(self, req: Envelope, error: str) -> None:
        await self.hub.publish(
            req.child(
                "tool.result",
                NERVE_SOURCE,
                correlation_id=req.id,
                payload={"name": READ_SCREEN, "ok": False, "error": error},
            )
        )

    async def _answer_read(self, observed: Envelope, read: _Read) -> None:
        """観察係の答えを、頭の read_screen の結果にする。"""
        read.timer.cancel()
        p = observed.payload
        if not p.get("ok"):
            await self._read_failed(read.call, f"観察係が失敗: {p.get('error')}")
            return
        result: dict[str, Any] = {
            "question": read.question,
            "answer": p.get("answer") or "",
            "activity": p.get("activity"),
            "game": p.get("game"),
            "details": p.get("details") or {},
        }
        await self.hub.publish(
            observed.child(
                "tool.result",
                OBSERVER_SOURCE,
                correlation_id=read.call.id,
                payload={"name": READ_SCREEN, "ok": True, "result": result},
            )
        )

    # ---- 見張り ----------------------------------------------------------

    def tools(self) -> list[ToolSpec]:
        """頭に見せるツール。神経が持つ見張りのツールと、プラグインが名乗ったツール。"""
        builtin = [*BUILTIN_TOOLS, *((PACE_TOOL,) if self.pace is not None else ())]
        own = {t.name for t in builtin}
        return [*builtin, *(t for t in self.hub.plugins.tools() if t.name not in own)]

    # ---- 観察の頻度 ------------------------------------------------------

    def _apply_pace(self) -> None:
        """観察の頻度を、観察係の間隔と頭が自分から話す間隔に当てる。"""
        if self.pace is None:
            return
        self.state = replace(
            self.state, config=replace(self.state.config, proactive_cooldown_sec=self.pace.cooldown)
        )
        if self.observer is not None:
            self.observer.min_gap = self.pace.gap
            self.observer.pace_note = self.pace.observer_text()

    async def _pace_tool(self, req: Envelope) -> None:
        """頭の set_observe_mode。切り替えたら pace.changed を記録するだけで頭は呼ばない
        (次の呼び出しから「観察の頻度」に出る)。引数がおかしいときだけ tool.result で理由を返す。"""
        assert self.pace is not None
        args = cast(dict[str, Any], req.payload["arguments"])
        try:
            payload = self.pace.set(args, self.clock())
        except PaceError as e:
            await self.hub.publish(
                req.child(
                    "tool.result",
                    NERVE_SOURCE,
                    correlation_id=req.id,
                    payload={"name": SET_OBSERVE_MODE, "ok": False, "error": str(e)},
                )
            )
            return
        self._apply_pace()
        log.info("observe mode: %s (%s)", payload["mode"], payload["reason"])
        await self.hub.publish(req.child("pace.changed", NERVE_SOURCE, payload=payload))
        self._emit_turn(self.state.phase, req, [])

    def _screen_watches(self) -> list[dict[str, str]]:
        """観察係に画面で確かめてもらう見張り。"""
        return [{"id": w.id, "screen": w.screen or ""} for w in self.store.watches.screens()]

    async def _watch_tool(self, req: Envelope) -> None:
        """頭の watch / unwatch。登録できたら watch.changed を記録するだけで頭は呼ばない
        (次の呼び出しから「見張り中」に出る)。できなかったときだけ tool.result で理由を返す。"""
        name = str(req.payload["name"])
        args = cast(dict[str, Any], req.payload["arguments"])
        watches = self.store.watches
        try:
            if name == WATCH:
                w, now_true = watches.add(args, self.store.facts, req.ts)
                if w.screen is not None and self.observer is None:
                    watches.remove(w.id)
                    raise WatchError(
                        "画面を見る係(観察係)が設定されていないので、screen の見張りはできない"
                    )
                payload: dict[str, Any] = {"action": "added", "watch": w.to_json(), "now": now_true}
                if w.when:
                    payload["values"] = current_values(w, self.store.facts)
            else:
                wid = str(args.get("id") or "")
                gone = watches.remove(wid)
                if gone is None:
                    raise WatchError(f"見張り {wid!r} は無い")
                payload = {"action": "removed", "watch": gone.to_json()}
        except WatchError as e:
            await self.hub.publish(
                req.child(
                    "tool.result",
                    NERVE_SOURCE,
                    correlation_id=req.id,
                    payload={"name": name, "ok": False, "error": str(e)},
                )
            )
            return
        self._dirty = True
        await self.hub.publish(req.child("watch.changed", NERVE_SOURCE, payload=payload))
        self._emit_turn(self.state.phase, req, [])

    async def _check_watches(self, cause: Envelope) -> None:
        """値の見張りを確かめる。状態ストアが変わったかどうかに関わらず毎回(安い)。"""
        if not self.store.watches.items:
            return
        await self._fire(cause, self.store.watches.check_values(self.store.facts, cause.ts))

    async def _check_screen_watches(self, observed: Envelope) -> None:
        p = observed.payload
        asked = [str(i) for i in cast(list[Any], p.get("watches") or [])]
        if not asked:
            return
        hits = [str(i) for i in cast(list[Any], p.get("watch_hits") or [])]
        await self._fire(observed, self.store.watches.check_screen(asked, hits, observed.ts))

    async def _fire(self, cause: Envelope, fired: list[Watch]) -> None:
        if not fired:
            return
        self._dirty = True
        for w in fired:
            payload: dict[str, Any] = {
                "watch_id": w.id,
                "asked": w.text,
                "condition": w.condition,
                "repeat": w.repeat,
            }
            if w.when:
                payload["values"] = current_values(w, self.store.facts)
            log.info("watch %s fired: %s (%s)", w.id, w.text, w.condition)
            await self.hub.publish(cause.child("watch.fired", NERVE_SOURCE, payload=payload))

    async def _gather_later(self, cause: Envelope, seconds: float) -> None:
        """少し待って、同じ頃に来たイベントをまとめて頭に渡す合図を受信箱に戻す(記録にも残る)。"""
        await asyncio.sleep(seconds)
        await self.hub.publish(
            cause.child("turn.gather", NERVE_SOURCE, payload={"after_sec": seconds})
        )

    async def _send_mouth(self, cause: Envelope, type_: EventType, payload: dict[str, Any]) -> bool:
        return await self.hub.send_to(self.mouth, cause.child(type_, NERVE_SOURCE, payload=payload))

    async def _invoke_head(self, cmd: InvokeHead, cause: Envelope) -> None:
        if cmd.trigger == "utterance" and cmd.utterance:
            self.store.remember("player", cmd.utterance)
            self._dirty = True
        pace = self.pace.head_text(self.clock()) if self.pace is not None else None
        messages = build_messages(self.layers, self.store, cmd, self.tools(), pace=pace)
        now = self.clock()
        fresh = [
            (why, img) for t, why, img in self._head_images if now - t <= HEAD_IMAGE_MAX_AGE_SEC
        ]
        self._head_images = []
        fresh = fresh[-HEAD_IMAGES:]
        images = [img for _, img in fresh]
        if fresh:
            lines = ["", "# 添えた画像(古い順)"]
            lines += [f"- {i + 1}枚目: {why}" for i, (why, _) in enumerate(fresh)]
            lines.append(
                "画像は自分の目で確かめる。観察係の文と画像が食い違っていたら、画像を信じる。"
            )
            messages[-1] = {**messages[-1], "content": messages[-1]["content"] + "\n".join(lines)}
        invoke = cause.child(
            "head.invoke",
            NERVE_SOURCE,
            payload={
                "invocation_id": cmd.invocation_id,
                "trigger": cmd.trigger,
                "utterance": cmd.utterance,
                "results": len(cmd.results),
                "model": self.head.model,
                "messages": messages,
                "images": len(images),
            },
        )
        await self.hub.publish(invoke)
        self._head_task = asyncio.create_task(
            self._call_head(cmd.invocation_id, messages, invoke, images),
            name=f"head:{self.session_id}:{cmd.invocation_id}",
        )

    async def _call_head(
        self,
        invocation_id: int,
        messages: list[dict[str, str]],
        invoke: Envelope,
        images: list[str] | None = None,
    ) -> None:
        started = time.monotonic()
        payload: dict[str, Any] = {"invocation_id": invocation_id}
        try:
            completion, parsed = await asyncio.wait_for(
                self._ask_head(messages, images or []), self.head_timeout
            )
            payload |= {"model": completion.model, "usage": completion.usage}
            if parsed.output is not None:
                payload |= {"ok": True, "repair_stage": parsed.stage}
                payload |= parsed.output.model_dump(mode="json")
            else:
                # 直せなかったら、そのターンは話さない。壊れた出力は画面と記録に残す
                payload |= {
                    "ok": False,
                    "speak": False,
                    "error": parsed.error,
                    "raw": completion.text,
                }
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            log.warning("head call timed out after %.0fs", self.head_timeout)
            payload |= {
                "ok": False,
                "speak": False,
                "error": f"頭が {self.head_timeout:.0f} 秒たっても答えなかった",
            }
        except Exception as e:
            log.warning("head call failed: %r", e)
            payload |= {"ok": False, "speak": False, "error": repr(e)}
        payload["latency_ms"] = round((time.monotonic() - started) * 1000)
        reply = invoke.child(
            "head.reply",
            f"head@{self.head.name}",
            correlation_id=invoke.id,
            payload=payload,
        )
        await self.hub.publish(reply)

    async def _ask_head(
        self, messages: list[dict[str, str]], images: list[str]
    ) -> tuple[Completion, Parsed]:
        completion = await self.head.complete(messages, images)
        return completion, await parse_head_output(completion.text, self.system_repair)

    # ---- 観測 ------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        s = self.state
        return {
            "kind": "turn",
            "session_id": self.session_id,
            "phase": s.phase.value,
            "queue": len(s.queue),
            "in_flight": s.in_flight,
            "speaking": s.speaking,
            "head": {"name": self.head.name, "model": self.head.model},
            "pace": self.pace.to_json(self.clock()) if self.pace is not None else None,
            "store": self.store.to_json(),
        }

    def _emit_turn(self, prev: Phase, env: Envelope, cmds: list[Command]) -> None:
        self.hub.emit(
            {
                **self.snapshot(),
                "prev": prev.value,
                "input": env.type,
                "input_id": env.id,
                "commands": [type(c).__name__ for c in cmds],
            }
        )
