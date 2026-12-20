"""guide-mouth: 頭の返事を声で読み上げる口のプラグイン。

    uv run guide-mouth                      # 同じPCの VOICEVOX と神経につなぐ
    uv run guide-mouth --list-speakers      # 声(話者)の番号を一覧する
    uv run guide-mouth --say "テストです"    # 神経につながず、その文だけ読む

神経から tts.play が来たら文ごとに声を作り(1文目を鳴らしているあいだに2文目を作る)、
鳴らし終えたら tts.done を返す。プレイヤーが話し始めて tts.stop が来たら途中で止める。
エンジンにつながらないときも tts.done は返す(会話は止めない。文字の返事は届く)。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import sys
from collections.abc import Sequence

from guide.dotenv import load_dotenv
from guide.mouth.player import Player, SilentPlayer, default_player
from guide.mouth.text import chunks
from guide.mouth.voicevox import DEFAULT_URL, EngineError, Voice, VoicevoxEngine
from guide.plugin import Plugin

log = logging.getLogger("guide.mouth")

COMPONENT = "mouth"
DEFAULT_SPEAKER = 3
"""VOICEVOX のずんだもん(ノーマル)。AivisSpeech などでは番号が違うので --list-speakers で探す。"""


class Mouth:
    """読み上げ1つぶんを受け持つ。同時に鳴らすのは1つだけ。"""

    def __init__(self, plugin: Plugin, engine: VoicevoxEngine, voice: Voice, player: Player):
        self.plugin = plugin
        self.engine = engine
        self.voice = voice
        self.player = player
        self._task: asyncio.Task[None] | None = None
        self._utt: int | None = None
        plugin.on_speak(self.speak)
        plugin.on_stop(self.stop)

    def speak(self, utterance_id: int, text: str) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()  # 前のが残っていれば止める(その分の tts.done は前のタスクが返す)
        self._utt = utterance_id
        self._task = asyncio.create_task(self._speak(utterance_id, text))

    def stop(self, utterance_id: int | None) -> None:
        if self._task is None or self._task.done():
            return
        if utterance_id is not None and utterance_id != self._utt:
            return
        self._task.cancel()

    async def wait(self) -> None:
        if self._task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _speak(self, utterance_id: int, text: str) -> None:
        interrupted = False
        try:
            await self.read_aloud(text)
        except asyncio.CancelledError:
            interrupted = True
            log.info("stopped utterance %s", utterance_id)
        except EngineError as e:
            log.warning("声を作れませんでした: %s", e)
        except Exception:
            log.exception("読み上げに失敗しました")
        finally:
            self.plugin.speak_done(utterance_id, interrupted)

    async def read_aloud(self, text: str) -> None:
        """文ごとに作って鳴らす。鳴らしているあいだに次の文を作っておく。"""
        parts = chunks(text)
        if not parts:
            return
        pending = asyncio.create_task(self.engine.synthesize(parts[0], self.voice))
        try:
            for i in range(len(parts)):
                wav = await pending
                if i + 1 < len(parts):
                    pending = asyncio.create_task(self.engine.synthesize(parts[i + 1], self.voice))
                await self.player.play(wav)
        finally:
            if not pending.done():
                pending.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await pending


def _float_env(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        log.warning("%s=%r は数ではないので %s を使います", name, raw, default)
        return default


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="guide-mouth", description="頭の返事を声で読み上げる口")
    p.add_argument("--hub", default=os.environ.get("GUIDE_HUB_URL", "ws://127.0.0.1:8765"))
    p.add_argument("--session", default=os.environ.get("GUIDE_SESSION", "main"))
    p.add_argument(
        "--token",
        default=os.environ.get("GUIDE_TOKEN") or None,
        help="神経の合言葉(GUIDE_TOKEN)。神経に設定してあるときだけ要る",
    )
    p.add_argument(
        "--engine",
        default=os.environ.get("GUIDE_TTS_URL") or DEFAULT_URL,
        help=f"VOICEVOX 互換エンジンのアドレス(GUIDE_TTS_URL、既定 {DEFAULT_URL})",
    )
    p.add_argument(
        "--speaker",
        type=int,
        default=int(_float_env("GUIDE_TTS_SPEAKER", DEFAULT_SPEAKER)),
        help="声の番号(GUIDE_TTS_SPEAKER)。--list-speakers で一覧",
    )
    p.add_argument("--speed", type=float, default=_float_env("GUIDE_TTS_SPEED", 1.0))
    p.add_argument("--pitch", type=float, default=_float_env("GUIDE_TTS_PITCH", 0.0))
    p.add_argument("--intonation", type=float, default=_float_env("GUIDE_TTS_INTONATION", 1.0))
    p.add_argument("--volume", type=float, default=_float_env("GUIDE_TTS_VOLUME", 1.0))
    p.add_argument("--list-speakers", action="store_true", help="声の番号を一覧して終わる")
    p.add_argument("--say", help="神経につながず、この文だけ読んで終わる(試し用)")
    p.add_argument("--silent", action="store_true", help="鳴らさない(長さぶん待つだけ。試し用)")
    return p.parse_args(argv)


async def _list_speakers(engine: VoicevoxEngine) -> int:
    try:
        speakers = await engine.speakers()
    except EngineError as e:
        print(f"{e}\nVOICEVOX(か互換のエンジン)を起動してから、もう一度試してください。")
        return 1
    for sid, name in speakers:
        print(f"{sid:>12}  {name}")
    return 0


async def _check(engine: VoicevoxEngine, speaker: int) -> None:
    """起動時に、エンジンと声の番号を確かめてログに出す(だめでも口は名乗る)。"""
    try:
        speakers = dict(await engine.speakers())
    except EngineError as e:
        log.warning("%s。VOICEVOX を起動すると読み上げます(それまでは文字だけ)", e)
        return
    if speaker in speakers:
        log.info("voice: %s (%s) via %s", speakers[speaker], speaker, engine.url)
    else:
        log.warning(
            "声の番号 %s はエンジン %s にありません。guide-mouth --list-speakers で探してください",
            speaker,
            engine.url,
        )


async def run(args: argparse.Namespace) -> int:
    engine = VoicevoxEngine(args.engine)
    try:
        if args.list_speakers:
            return await _list_speakers(engine)
        player = SilentPlayer() if args.silent else default_player()
        if player is None:
            log.error(
                "音を鳴らす方法がありません(afplay / paplay / aplay / ffplay のどれかが要ります)"
            )
            return 1
        voice = Voice(
            speaker=args.speaker,
            speed=args.speed,
            pitch=args.pitch,
            intonation=args.intonation,
            volume=args.volume,
        )
        if args.say:
            plugin = Plugin("声", component=COMPONENT)
            mouth = Mouth(plugin, engine, voice, player)
            try:
                await mouth.read_aloud(args.say)
            except EngineError as e:
                print(e)
                return 1
            return 0
        await _check(engine, args.speaker)
        plugin = Plugin(
            "声(VOICEVOX)",
            component=COMPONENT,
            hub=args.hub,
            session=args.session,
            token=args.token,
            version="0.1.0",
        )
        Mouth(plugin, engine, voice, player)
        await plugin.run()
        return 0
    finally:
        await engine.aclose()


def main(argv: Sequence[str] | None = None) -> None:
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    args = parse_args(argv)
    code = 0
    with contextlib.suppress(KeyboardInterrupt):
        code = asyncio.run(run(args))
    sys.exit(code)


if __name__ == "__main__":
    main()
