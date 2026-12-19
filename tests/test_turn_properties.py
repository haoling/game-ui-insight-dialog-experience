"""ランダムな入力列で、ターン制御の約束が破れないことを確かめる。"""

from hypothesis import given, settings
from hypothesis import strategies as st

from guide.turn import (
    CancelHead,
    GameEvent,
    GatherDue,
    HeadReply,
    Input,
    InvokeHead,
    Phase,
    ResultArrived,
    ScreenClassified,
    Speak,
    SpeechEnd,
    SpeechStart,
    SttFinal,
    TtsDone,
    TurnConfig,
    TurnState,
    step,
)

inputs = st.one_of(
    st.builds(SpeechStart),
    st.builds(SpeechEnd),
    st.builds(SttFinal, st.sampled_from(["", " ", "hi", "次どこ"])),
    st.builds(
        HeadReply,
        invocation_id=st.integers(1, 6),
        speak=st.booleans(),
        message=st.sampled_from(["", "うん", "そこだよ"]),
    ),
    st.builds(TtsDone, utterance_id=st.integers(1, 6)),
    st.builds(ResultArrived, correlation_id=st.sampled_from(["a", "b", "c"])),
    st.builds(GameEvent, kind=st.just("ev"), now=st.floats(0, 1000)),
    st.builds(GatherDue),
    st.builds(
        ScreenClassified, scene=st.just("s"), frame_ref=st.just("f"), auto_read=st.booleans()
    ),
)


@settings(max_examples=500)
@given(st.lists(inputs, max_size=60), st.sampled_from([0.0, 3.0]))
def test_invariants(seq: list[Input], gather_sec: float) -> None:
    s = TurnState(config=TurnConfig(gather_sec=gather_sec))
    in_flight: set[int] = set()
    received: list[int] = []
    delivered: list[int] = []
    for inp in seq:
        if isinstance(inp, ResultArrived):
            received.append(id(inp))
        prev = s
        s, cmds = step(s, inp)
        invokes = [c for c in cmds if isinstance(c, InvokeHead)]
        cancels = [c for c in cmds if isinstance(c, CancelHead)]

        # 頭の呼び出しは同時に1本まで
        assert len(invokes) <= 1
        for c in cancels:
            in_flight.discard(c.invocation_id)
        if isinstance(inp, HeadReply) and inp.invocation_id == prev.in_flight:
            in_flight.discard(inp.invocation_id)
        for c in invokes:
            assert not in_flight, "head invoked while another is in flight"
            in_flight.add(c.invocation_id)
            delivered.extend(id(r) for r in c.results)
        if cancels:
            # 取り消した呼び出しの結果はキューに戻る
            for r in prev.in_flight_results:
                delivered.remove(id(r))

        # 状態の整合
        assert (s.phase is Phase.THINKING) == (s.in_flight is not None)
        assert (s.phase is Phase.SPEAKING) == (s.speaking is not None)
        if s.phase is not Phase.THINKING:
            assert s.in_flight_results == ()
        # まとめて待っているイベントは、頭を呼ぶときに必ず渡す
        if s.phase in (Phase.THINKING, Phase.SPEAKING):
            assert s.gathering == ()
        # 結果の発話が割り込みなしに出るのは、待機に戻ってから
        if any(isinstance(c, Speak) for c in cmds):
            assert isinstance(inp, HeadReply)

    # 結果は失われない: 頭に渡したか、キューか、呼び出し中に含まれている
    assert sorted(received) == sorted([*delivered, *(id(r) for r in s.queue)])


@settings(max_examples=300)
@given(st.lists(inputs, max_size=60))
def test_one_head_call_between_speech_end_and_voice(seq: list[Input]) -> None:
    """発話終了から、頭の返事が届くまでに、頭は1回しか呼ばれない。

    返事(speak=false を含む)が届いた後に結果キューで呼ばれるのは、別のターンとして数える。
    """
    s = TurnState()
    counting = False
    count = 0
    for inp in seq:
        prev = s
        s, cmds = step(s, inp)
        if isinstance(inp, SpeechEnd) and prev.phase is Phase.LISTENING:
            counting, count = True, 0
            continue
        if not counting:
            continue
        if isinstance(inp, HeadReply) and inp.invocation_id == prev.in_flight:
            counting = False  # 返事が届いた: このターンの頭は終わり
            continue
        if isinstance(inp, SpeechStart):
            counting = False  # 次の発話に移った
            continue
        count += sum(isinstance(c, InvokeHead) for c in cmds)
        assert count <= 1
