"""ハブ本体。ネットワークから切り離してテストできるようにしてある。"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from guide.ear.audio import ClipStore
from guide.hub.plugins import PluginInfo, PluginRegistry, component_of
from guide.hub.recorder import JsonlRecorder
from guide.protocol import Envelope

Handler = Callable[[Envelope], Awaitable[None]]
Sender = Callable[[Envelope], Awaitable[None]]
TapEvent = dict[str, Any]
Tap = Callable[[TapEvent], None]
"""ハブの出来事を横から覗く関数。ブロックしてはいけない(キューに積むだけにする)。"""


class Hub:
    """封筒を受けて、重複を捨て、記録し、購読者へ振り分ける。"""

    def __init__(self, recorder: JsonlRecorder | None = None, dedupe_window: int = 4096) -> None:
        self._recorder = recorder
        self._handlers: list[tuple[str, Handler]] = []
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._dedupe_window = dedupe_window
        self._clients: dict[str, Sender] = {}
        self._taps: list[Tap] = []
        self.plugins = PluginRegistry()
        """つながっているプラグインの名乗り(plugin.hello)。"""
        self.clips = ClipStore()
        """耳から届いた、押して話しているあいだの音。"""

    def add_tap(self, tap: Tap) -> None:
        self._taps.append(tap)

    def remove_tap(self, tap: Tap) -> None:
        if tap in self._taps:
            self._taps.remove(tap)

    def subscribe(self, type_prefix: str, handler: Handler) -> None:
        """type が type_prefix と一致するか、``type_prefix.`` で始まるイベントを受け取る。

        空文字はすべてのイベントを受け取る。
        """
        self._handlers.append((type_prefix, handler))

    def connect(self, component: str, sender: Sender) -> None:
        self._clients[component] = sender
        self._emit({"kind": "component", "component": component, "status": "connected"})

    def disconnect(
        self, component: str, *, sender: Sender | None = None, left: bool = False
    ) -> None:
        """切れた。sender を渡すと、その接続がまだ今のものであるときだけ外す
        (同じ名前でつなぎ直した新しい接続を、古い接続の後始末で消さないため)。

        left=True は自分から閉じた(ブラウザのページを閉じた等)。ダッシュボードは図から消す。
        False は切れた(落ちた・ネットワーク)で、赤く残す。
        """
        if sender is not None and self._clients.get(component) is not sender:
            return
        if self._clients.pop(component, None) is not None:
            status = "left" if left else "disconnected"
            self._emit({"kind": "component", "component": component, "status": status})
        if self.plugins.forget(component) is not None:
            self._emit({"kind": "plugin", "component": component, "status": "gone"})

    @property
    def components(self) -> frozenset[str]:
        return frozenset(self._clients)

    async def send_to(self, component: str, env: Envelope, *, record: bool = True) -> bool:
        """神経から特定のコンポーネント(eye、mouth など)へ送る。送れたら True。

        すでに publish して記録した封筒をそのまま転送するときは record=False(二重に残さない)。
        """
        sender = self._clients.get(component)
        if sender is None:
            return False
        if record:
            self._record(env)
        self._emit({"kind": "envelope", "dir": "out", "to": component, "envelope": _dump(env)})
        await sender(env)
        return True

    async def publish(self, env: Envelope) -> bool:
        """受け取ったイベントを処理する。重複(同じid)なら何もせず False。"""
        if env.id in self._seen:
            return False
        self._seen[env.id] = None
        if len(self._seen) > self._dedupe_window:
            self._seen.popitem(last=False)
        self._record(env)
        self._emit({"kind": "envelope", "dir": "in", "envelope": _dump(env)})
        if env.type == "plugin.hello":
            # 記録の再生でも台帳が埋まるよう、WSではなくここで覚える
            info = PluginInfo.from_hello(component_of(env.source), env.payload)
            self.plugins.register(info)
            self._emit({"kind": "plugin", "status": "hello", "plugin": info.to_json()})
        for prefix, handler in list(self._handlers):
            if _matches(prefix, env.type):
                await handler(env)
        return True

    def emit(self, ev: TapEvent) -> None:
        """封筒以外の出来事(ターン状態の変化など)をタップに流す。"""
        self._emit(ev)

    def _emit(self, ev: TapEvent) -> None:
        ev = {"at": datetime.now(UTC).isoformat(), **ev}
        for tap in list(self._taps):
            tap(ev)

    def _record(self, env: Envelope) -> None:
        if self._recorder is not None:
            self._recorder.write(env)


def _matches(prefix: str, type_: str) -> bool:
    return prefix == "" or type_ == prefix or type_.startswith(prefix + ".")


def _dump(env: Envelope) -> dict[str, Any]:
    return env.model_dump(mode="json")
