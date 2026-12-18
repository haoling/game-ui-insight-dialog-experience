"""ハブ本体。ネットワークから切り離してテストできるようにしてある。"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Awaitable, Callable

from guide.hub.recorder import JsonlRecorder
from guide.protocol import Envelope

Handler = Callable[[Envelope], Awaitable[None]]
Sender = Callable[[Envelope], Awaitable[None]]


class Hub:
    """封筒を受けて、重複を捨て、記録し、購読者へ振り分ける。"""

    def __init__(self, recorder: JsonlRecorder | None = None, dedupe_window: int = 4096) -> None:
        self._recorder = recorder
        self._handlers: list[tuple[str, Handler]] = []
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._dedupe_window = dedupe_window
        self._clients: dict[str, Sender] = {}

    def subscribe(self, type_prefix: str, handler: Handler) -> None:
        """type が type_prefix と一致するか、``type_prefix.`` で始まるイベントを受け取る。

        空文字はすべてのイベントを受け取る。
        """
        self._handlers.append((type_prefix, handler))

    def connect(self, component: str, sender: Sender) -> None:
        self._clients[component] = sender

    def disconnect(self, component: str) -> None:
        self._clients.pop(component, None)

    @property
    def components(self) -> frozenset[str]:
        return frozenset(self._clients)

    async def send_to(self, component: str, env: Envelope) -> bool:
        """神経から特定のコンポーネント(eye、mouth など)へ送る。送れたら True。"""
        sender = self._clients.get(component)
        if sender is None:
            return False
        self._record(env)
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
        for prefix, handler in list(self._handlers):
            if _matches(prefix, env.type):
                await handler(env)
        return True

    def _record(self, env: Envelope) -> None:
        if self._recorder is not None:
            self._recorder.write(env)


def _matches(prefix: str, type_: str) -> bool:
    return prefix == "" or type_ == prefix or type_.startswith(prefix + ".")
