"""session_id ごとにセッションを作り、ハブからの封筒を受信箱に振り分ける。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any, cast

from guide.ear.stt import SttConfig, Transcriber
from guide.head import Head, PromptLayers
from guide.head.output import SystemRepair
from guide.hub.core import Hub
from guide.hub.plugins import component_of
from guide.observe import Asker, Budget, CapturePolicy
from guide.pace import PaceConfig
from guide.protocol import Envelope
from guide.session.session import Session
from guide.statedb import StateDB
from guide.turn import TurnConfig


class SessionManager:
    def __init__(
        self,
        hub: Hub,
        head: Head,
        *,
        system_repair: SystemRepair | None = None,
        layers: PromptLayers | None = None,
        clock: Callable[[], float] | None = None,
        db: StateDB | None = None,
        policy: CapturePolicy | None = None,
        observer_model: Asker | None = None,
        budget: Budget | None = None,
        turn: TurnConfig | None = None,
        observer_hints: bool = True,
        read_timeout: float | None = None,
        head_timeout: float | None = None,
        pace: PaceConfig | None = None,
        stt: Transcriber | None = None,
        stt_config: SttConfig | None = None,
    ) -> None:
        self.hub = hub
        self.stt = stt
        self.stt_config = stt_config
        self.head = head
        self.system_repair = system_repair
        self.layers = layers or PromptLayers()
        self._clock = clock
        self.db = db
        self.policy = policy or CapturePolicy(db=db)
        self.observer_model = observer_model
        self.budget = budget or Budget()
        """観察係の予算はセッションをまたいで1つ。"""
        self.turn = turn
        self.observer_hints = observer_hints
        self.read_timeout = read_timeout
        self.head_timeout = head_timeout
        self.pace = pace
        self.sessions: dict[str, Session] = {}
        hub.subscribe("", self._route)

    def get(self, session_id: str, game: str | None = None) -> Session:
        s = self.sessions.get(session_id)
        if s is None:
            kw: dict[str, Any] = {} if self._clock is None else {"clock": self._clock}
            s = Session(
                session_id,
                self.hub,
                self.head,
                system_repair=self.system_repair,
                layers=self.layers,
                game=game,
                db=self.db,
                policy=self.policy,
                observer_model=self.observer_model,
                budget=self.budget,
                turn=self.turn,
                observer_hints=self.observer_hints,
                pace=self.pace,
                stt=self.stt,
                stt_config=self.stt_config,
                **({} if self.read_timeout is None else {"read_timeout": self.read_timeout}),
                **({} if self.head_timeout is None else {"head_timeout": self.head_timeout}),
                **kw,
            )
            self.sessions[session_id] = s
            s.start()
        return s

    async def _route(self, env: Envelope) -> None:
        self.get(env.session_id, env.game).inbox.put_nowait(env)
        if env.type == "plugin.hello" and _names_mouth(env):
            # 口はどのセッションの返事も読むので、全部のセッションの読み残しを見る
            for s in list(self.sessions.values()):
                await s.replay_unspoken(component_of(env.source))

    async def wait_idle(self) -> None:
        # 処理中に別セッションへ封筒が流れることもあるので、全部静かになるまで繰り返す
        while True:
            for s in list(self.sessions.values()):
                await s.wait_idle()
            if all(s.inbox.empty() for s in self.sessions.values()):
                await asyncio.sleep(0)
                if all(s.inbox.empty() for s in self.sessions.values()):
                    return

    def snapshot(self) -> list[dict[str, Any]]:
        return [s.snapshot() for s in self.sessions.values()]

    async def aclose(self) -> None:
        for s in list(self.sessions.values()):
            await s.aclose()
        self.sessions.clear()
        if self.stt is not None:
            await self.stt.aclose()


def _names_mouth(env: Envelope) -> bool:
    provides = env.payload.get("provides")
    return isinstance(provides, dict) and bool(cast(dict[str, Any], provides).get("mouth"))
