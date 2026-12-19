"""ターン状態遷移の単体テスト。状態遷移図の矢印1本ごとに1つ以上。"""

from guide.turn import (
    ApplyStateUpdate,
    CancelHead,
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
from guide.turn.machine import Command


def run(inputs: list[Input], state: TurnState | None = None) -> tuple[TurnState, list[Command]]:
    s = state or TurnState()
    out: list[Command] = []
    for i in inputs:
        s, cmds = step(s, i)
        out.extend(cmds)
    return s, out


def test_idle_to_listening_on_speech_start() -> None:
    s, cmds = run([SpeechStart()])
    assert s.phase is Phase.LISTENING
    assert cmds == []


def test_speech_end_requests_stt_finalize() -> None:
    s, cmds = run([SpeechStart(), SpeechEnd()])
    assert s.phase is Phase.FINALIZING
    assert cmds == [FinalizeStt()]


def test_stt_final_invokes_head_once() -> None:
    s, cmds = run([SpeechStart(), SpeechEnd(), SttFinal("次どこ?")])
    assert s.phase is Phase.THINKING
    invokes = [c for c in cmds if isinstance(c, InvokeHead)]
    assert len(invokes) == 1
    assert invokes[0].trigger == "utterance"
    assert invokes[0].utterance == "次どこ?"


def test_empty_stt_final_returns_to_idle() -> None:
    s, cmds = run([SpeechStart(), SpeechEnd(), SttFinal("  ")])
    assert s.phase is Phase.IDLE
    assert not any(isinstance(c, InvokeHead) for c in cmds)


def test_speak_true_goes_to_speaking() -> None:
    s, cmds = run(
        [SpeechStart(), SpeechEnd(), SttFinal("hi"), HeadReply(1, speak=True, message="やあ")]
    )
    assert s.phase is Phase.SPEAKING
    assert Speak(utterance_id=1, message="やあ") in cmds


def test_speak_false_goes_to_idle() -> None:
    s, _ = run([SpeechStart(), SpeechEnd(), SttFinal("hi"), HeadReply(1, speak=False)])
    assert s.phase is Phase.IDLE


def test_tts_done_goes_to_idle() -> None:
    s, _ = run(
        [
            SpeechStart(),
            SpeechEnd(),
            SttFinal("hi"),
            HeadReply(1, speak=True, message="やあ"),
            TtsDone(1),
        ]
    )
    assert s.phase is Phase.IDLE


def test_stale_head_reply_is_ignored() -> None:
    s, cmds = run(
        [SpeechStart(), SpeechEnd(), SttFinal("hi"), HeadReply(99, speak=True, message="x")]
    )
    assert s.phase is Phase.THINKING
    assert not any(isinstance(c, Speak) for c in cmds)


def test_barge_in_while_speaking() -> None:
    s, cmds = run(
        [
            SpeechStart(),
            SpeechEnd(),
            SttFinal("hi"),
            HeadReply(1, speak=True, message="やあ"),
            SpeechStart(),
        ]
    )
    assert s.phase is Phase.LISTENING
    assert cmds[-1] == Interrupt(utterance_id=1)
    assert s.speaking is None


def test_barge_in_while_thinking_cancels_head_and_keeps_results() -> None:
    r = ResultArrived("req_1", {"mob": "x"})
    # 待機中に結果が来ると result で頭が呼ばれる。その最中にPTT
    s, cmds = run([r, SpeechStart()])
    assert s.phase is Phase.LISTENING
    assert CancelHead(invocation_id=1) in cmds
    assert s.queue == (r,)  # 取り消しても結果は消えない
    # 発話の頭呼び出しに、戻した結果が合流する
    s, cmds = run([SpeechEnd(), SttFinal("今の何?")], s)
    inv = next(c for c in cmds if isinstance(c, InvokeHead))
    assert inv.results == (r,)
    assert inv.invocation_id == 2


def test_results_wait_until_idle() -> None:
    r = ResultArrived("req_1")
    s, cmds = run(
        [SpeechStart(), SpeechEnd(), SttFinal("hi"), HeadReply(1, speak=True, message="うん"), r]
    )
    assert s.phase is Phase.SPEAKING
    assert not any(isinstance(c, InvokeHead) and c.trigger == "result" for c in cmds)
    s, cmds = run([TtsDone(1)], s)
    assert s.phase is Phase.THINKING
    assert cmds == [InvokeHead(invocation_id=2, trigger="result", utterance=None, results=(r,))]


def test_result_in_idle_invokes_head() -> None:
    r = ResultArrived("req_1")
    s, cmds = run([r])
    assert s.phase is Phase.THINKING
    assert cmds == [InvokeHead(invocation_id=1, trigger="result", utterance=None, results=(r,))]


def test_tool_calls_and_state_update_are_executed() -> None:
    reply = HeadReply(
        1,
        speak=True,
        message="読んでみるね",
        tool_calls=({"name": "read_screen", "args": {"tile": 7}},),
        state_update={"goal": "hunt"},
    )
    _, cmds = run([SpeechStart(), SpeechEnd(), SttFinal("#7見て"), reply])
    assert ApplyStateUpdate({"goal": "hunt"}) in cmds
    assert RunTools(1, ({"name": "read_screen", "args": {"tile": 7}},)) in cmds


def test_proactive_respects_cooldown() -> None:
    s, cmds = run([GameEvent("FSDJump", now=100.0)])
    assert s.phase is Phase.THINKING
    assert cmds[0] == InvokeHead(
        invocation_id=1,
        trigger="event",
        utterance=None,
        results=(),
        events=(GameEvent("FSDJump", now=100.0),),
    )
    s, _ = run([HeadReply(1, speak=False)], s)
    s, cmds = run([GameEvent("FSDJump", now=110.0)], s)
    assert cmds == []
    s, cmds = run([GameEvent("FSDJump", now=121.0)], s)
    assert len(cmds) == 1


def test_proactive_ignored_when_busy() -> None:
    _, cmds = run([SpeechStart(), GameEvent("FSDJump", now=1.0)])
    assert cmds == []


def test_auto_read_from_classification_in_any_phase() -> None:
    _, cmds = run([SpeechStart(), ScreenClassified("ff14.hunt_bill", "gamepc:ring:42", True)])
    assert cmds == [RequestRead("ff14.hunt_bill", "gamepc:ring:42")]
    _, cmds = run([ScreenClassified("ff14.map", "gamepc:ring:43", False)])
    assert cmds == []


def test_events_close_together_are_gathered_into_one_head_call() -> None:
    s = TurnState(config=TurnConfig(gather_sec=3.0))
    death = GameEvent("death", now=100.0, data={"text": "Dev was slain by Zombie"})
    screen = GameEvent("screen", now=102.0, data={"summary": "死亡画面が出た"})
    s, cmds = step(s, death)
    assert cmds == [WaitGather(3.0)]
    assert s.phase is Phase.IDLE
    s, cmds = step(s, screen)
    assert cmds == []
    s, cmds = step(s, GatherDue())
    assert cmds == [InvokeHead(1, "event", None, (), events=(death, screen))]
    assert s.gathering == ()
    # 返事のあとに遅れて来た合図では何もしない
    s, _ = step(s, HeadReply(1, speak=False))
    _, cmds = step(s, GatherDue())
    assert cmds == []


def test_gathered_events_ride_along_when_the_player_speaks() -> None:
    s = TurnState(config=TurnConfig(gather_sec=3.0))
    death = GameEvent("death", now=100.0)
    s, _ = step(s, death)
    s, _ = run([SpeechStart(), SpeechEnd()], s)
    s, cmds = step(s, SttFinal("いまの何?"))
    assert cmds == [InvokeHead(1, "utterance", "いまの何?", (), events=(death,))]
    _, cmds = step(s, GatherDue())
    assert cmds == []


def test_gathered_events_are_not_lost_after_an_empty_utterance() -> None:
    s = TurnState(config=TurnConfig(gather_sec=3.0))
    death = GameEvent("death", now=100.0)
    s, _ = step(s, death)
    s, _ = run([SpeechStart(), SpeechEnd()], s)
    s, cmds = step(s, SttFinal(""))
    assert cmds == [InvokeHead(1, "event", None, (), events=(death,))]


def test_requested_look_skips_the_cooldown() -> None:
    s, _ = run([GameEvent("death", now=100.0)])
    s, _ = run([HeadReply(1, speak=False)], s)
    s, cmds = run([GameEvent("screen", now=105.0, data={"requested": True})], s)
    assert len(cmds) == 1 and isinstance(cmds[0], InvokeHead)
