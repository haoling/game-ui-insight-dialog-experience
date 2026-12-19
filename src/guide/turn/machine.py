"""ターン制御の状態機械。

ネットワークも時計も触らない純粋な関数 ``step(state, input) -> (state, commands)`` として書く。
入出力は呼び出し側(セッションの受信箱タスク)が受け持つ。

守る約束:
- 頭の呼び出しは同時に1本まで
- ツールや読み取りの結果は結果キューに積み、待機に戻ってから頭を呼ぶ
  (発話終了から声が出るまでに頭が呼ばれるのは1回だけ)
- 頭の呼び出しを取り消しても、そこに含めた結果は失わない(キューに戻す)
- 発話開始(PTT押下やVADの検出)はどの状態でも最優先
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any, Literal

Trigger = Literal["utterance", "result", "event"]


class Phase(StrEnum):
    IDLE = "idle"  # 待機
    LISTENING = "listening"  # 録音
    FINALIZING = "finalizing"  # 確定待ち
    THINKING = "thinking"  # 思考(頭の呼び出し中)
    SPEAKING = "speaking"  # 発話


# ---- 入力 ---------------------------------------------------------------


@dataclass(frozen=True)
class SpeechStart:
    """発話開始。PTTなら ptt.down、VADなら声の検出。"""

    origin: Literal["ptt", "vad"] = "ptt"


@dataclass(frozen=True)
class SpeechEnd:
    """発話終了。PTTなら ptt.up、VADならターン終了の判定。"""


@dataclass(frozen=True)
class SttFinal:
    text: str


@dataclass(frozen=True)
class HeadReply:
    invocation_id: int
    speak: bool
    message: str = ""
    tool_calls: tuple[dict[str, Any], ...] = ()
    state_update: dict[str, Any] = field(default_factory=dict[str, Any])


@dataclass(frozen=True)
class TtsDone:
    utterance_id: int
    interrupted: bool = False


@dataclass(frozen=True)
class ResultArrived:
    """ツールや読み取り(read.result)の結果。"""

    correlation_id: str
    data: dict[str, Any] = field(default_factory=dict[str, Any])


@dataclass(frozen=True)
class GameEvent:
    """能動発話のきっかけになりうる画面やログのイベント。"""

    kind: str
    now: float
    data: dict[str, Any] = field(default_factory=dict[str, Any])
    image: str | None = None
    """頭に見せる画像(画面の切り抜きの data URI)。"""


@dataclass(frozen=True)
class ScreenClassified:
    scene: str
    frame_ref: str
    auto_read: bool = False
    notable: bool = False
    """True なら能動発話のきっかけにする(game.log の GameEvent と同じ扱い)。"""
    now: float = 0.0
    data: dict[str, Any] = field(default_factory=dict[str, Any])
    image: str | None = None


Input = (
    SpeechStart
    | SpeechEnd
    | SttFinal
    | HeadReply
    | TtsDone
    | ResultArrived
    | GameEvent
    | ScreenClassified
)


# ---- 命令 ---------------------------------------------------------------


@dataclass(frozen=True)
class Interrupt:
    """tts.stop を送り、パイプラインに割り込みを出す。"""

    utterance_id: int | None


@dataclass(frozen=True)
class CancelHead:
    invocation_id: int


@dataclass(frozen=True)
class FinalizeStt:
    """STTに確定を要求する。"""


@dataclass(frozen=True)
class InvokeHead:
    invocation_id: int
    trigger: Trigger
    utterance: str | None
    results: tuple[ResultArrived, ...]
    event: GameEvent | None = None


@dataclass(frozen=True)
class Speak:
    utterance_id: int
    message: str


@dataclass(frozen=True)
class RunTools:
    invocation_id: int
    tool_calls: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class ApplyStateUpdate:
    update: dict[str, Any]


@dataclass(frozen=True)
class RequestRead:
    scene: str
    frame_ref: str


Command = (
    Interrupt
    | CancelHead
    | FinalizeStt
    | InvokeHead
    | Speak
    | RunTools
    | ApplyStateUpdate
    | RequestRead
)


# ---- 状態 ---------------------------------------------------------------


@dataclass(frozen=True)
class TurnConfig:
    proactive_cooldown_sec: float = 20.0


@dataclass(frozen=True)
class TurnState:
    phase: Phase = Phase.IDLE
    config: TurnConfig = field(default_factory=TurnConfig)
    queue: tuple[ResultArrived, ...] = ()
    in_flight: int | None = None  # 呼び出し中の頭の invocation_id
    in_flight_results: tuple[ResultArrived, ...] = ()
    speaking: int | None = None  # 再生中の utterance_id
    next_invocation: int = 1
    next_utterance: int = 1
    last_proactive_at: float | None = None


def step(state: TurnState, inp: Input) -> tuple[TurnState, list[Command]]:
    """状態と入力から、次の状態と出す命令を決める。"""
    # どの状態でも共通に扱う入力
    if isinstance(inp, ResultArrived):
        state = replace(state, queue=(*state.queue, inp))
        if state.phase is Phase.IDLE:
            return _invoke(state, "result", None)
        return state, []
    if isinstance(inp, ScreenClassified):
        cmds: list[Command] = []
        if inp.auto_read:
            cmds.append(RequestRead(scene=inp.scene, frame_ref=inp.frame_ref))
        if inp.notable and state.phase is Phase.IDLE:
            ev = GameEvent(
                kind=f"screen:{inp.scene}", now=inp.now, data=dict(inp.data), image=inp.image
            )
            state, more = _maybe_proactive(state, ev)
            cmds.extend(more)
        return state, cmds
    if isinstance(inp, SpeechStart):
        return _speech_start(state)

    match state.phase:
        case Phase.IDLE:
            if isinstance(inp, GameEvent):
                return _maybe_proactive(state, inp)
            return state, []
        case Phase.LISTENING:
            if isinstance(inp, SpeechEnd):
                return replace(state, phase=Phase.FINALIZING), [FinalizeStt()]
            return state, []
        case Phase.FINALIZING:
            if isinstance(inp, SttFinal):
                text = inp.text.strip()
                if not text:
                    return _enter_idle(state)
                return _invoke(state, "utterance", text)
            return state, []
        case Phase.THINKING:
            if isinstance(inp, HeadReply) and inp.invocation_id == state.in_flight:
                return _on_head_reply(state, inp)
            return state, []
        case Phase.SPEAKING:
            if isinstance(inp, TtsDone) and inp.utterance_id == state.speaking:
                return _enter_idle(replace(state, speaking=None))
            return state, []


def _speech_start(state: TurnState) -> tuple[TurnState, list[Command]]:
    cmds: list[Command] = []
    if state.phase is Phase.SPEAKING:
        cmds.append(Interrupt(utterance_id=state.speaking))
        state = replace(state, speaking=None)
    elif state.phase is Phase.THINKING and state.in_flight is not None:
        cmds.append(Interrupt(utterance_id=None))
        cmds.append(CancelHead(invocation_id=state.in_flight))
        # 取り消した呼び出しに含めた結果は失わない
        state = replace(
            state,
            in_flight=None,
            queue=(*state.in_flight_results, *state.queue),
            in_flight_results=(),
        )
    return replace(state, phase=Phase.LISTENING), cmds


def _invoke(
    state: TurnState,
    trigger: Trigger,
    utterance: str | None,
    event: GameEvent | None = None,
) -> tuple[TurnState, list[Command]]:
    inv = state.next_invocation
    results = state.queue
    new_state = replace(
        state,
        phase=Phase.THINKING,
        in_flight=inv,
        in_flight_results=results,
        queue=(),
        next_invocation=inv + 1,
    )
    return new_state, [
        InvokeHead(
            invocation_id=inv,
            trigger=trigger,
            utterance=utterance,
            results=results,
            event=event,
        )
    ]


def _enter_idle(state: TurnState) -> tuple[TurnState, list[Command]]:
    state = replace(state, phase=Phase.IDLE)
    if state.queue:
        return _invoke(state, "result", None)
    return state, []


def _maybe_proactive(state: TurnState, ev: GameEvent) -> tuple[TurnState, list[Command]]:
    last = state.last_proactive_at
    if last is not None and ev.now - last < state.config.proactive_cooldown_sec:
        return state, []
    return _invoke(replace(state, last_proactive_at=ev.now), "event", None, event=ev)


def _on_head_reply(state: TurnState, reply: HeadReply) -> tuple[TurnState, list[Command]]:
    cmds: list[Command] = []
    if reply.state_update:
        cmds.append(ApplyStateUpdate(update=dict(reply.state_update)))
    if reply.tool_calls:
        cmds.append(RunTools(invocation_id=reply.invocation_id, tool_calls=reply.tool_calls))
    state = replace(state, in_flight=None, in_flight_results=())
    if reply.speak and reply.message.strip():
        utt = state.next_utterance
        cmds.append(Speak(utterance_id=utt, message=reply.message))
        return (
            replace(state, phase=Phase.SPEAKING, speaking=utt, next_utterance=utt + 1),
            cmds,
        )
    state, more = _enter_idle(state)
    return state, [*cmds, *more]
