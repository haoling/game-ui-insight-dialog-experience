"""プラグイン(感覚器・ツール・目)の名乗り(plugin.hello)を覚えておく台帳。

プラグインはハブのWSにつないだら最初に plugin.hello を送り、何ができるかを名乗る。
神経はゲーム専用のコードを持たずに、名乗りと封筒に書かれた申告だけで扱う。
仕様は docs/plugins.md。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, cast

_TOOL_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")


def component_of(source: str) -> str:
    """封筒の source(``component@host``)からコンポーネント名を取る。"""
    return source.split("@", 1)[0]


@dataclass(frozen=True)
class ToolSpec:
    """頭が呼べるツール。parameters は JSON Schema(object)。"""

    name: str
    description: str
    parameters: dict[str, Any] = field(default_factory=dict[str, Any])

    def to_json(self) -> dict[str, Any]:
        return {"name": self.name, "description": self.description, "parameters": self.parameters}


@dataclass(frozen=True)
class PluginInfo:
    component: str
    name: str
    version: str = ""
    game_id: str | None = None
    game_name: str | None = None
    sense: bool = False
    say: bool = False
    mouth: bool = False
    """声に出す口。tts.play を読み上げ、終わったら tts.done を返す。"""
    eye: str | None = None
    """目なら、見せる画面の呼び名(「Switchの画面」など)。目でなければ None。"""
    tools: tuple[ToolSpec, ...] = ()

    @classmethod
    def from_hello(cls, component: str, payload: dict[str, Any]) -> PluginInfo:
        """plugin.hello の payload を読む。分からない欄は無視し、壊れた欄は無かったことにする。"""
        game = payload.get("game")
        g = cast(dict[str, Any], game) if isinstance(game, dict) else {}
        raw_provides = payload.get("provides")
        provides = cast(dict[str, Any], raw_provides) if isinstance(raw_provides, dict) else {}
        eye_raw = provides.get("eye")
        eye: str | None = None
        if isinstance(eye_raw, dict):
            eye = str(cast(dict[str, Any], eye_raw).get("label") or "") or component
        elif eye_raw is True:
            eye = component
        tools: list[ToolSpec] = []
        raw_tools = provides.get("tools")
        for t in cast(list[Any], raw_tools) if isinstance(raw_tools, list) else []:
            if not isinstance(t, dict):
                continue
            td = cast(dict[str, Any], t)
            name = str(td.get("name") or "")
            if not _TOOL_NAME_RE.match(name):
                continue
            params = td.get("parameters")
            tools.append(
                ToolSpec(
                    name=name,
                    description=str(td.get("description") or ""),
                    parameters=(
                        cast(dict[str, Any], params)
                        if isinstance(params, dict)
                        else {"type": "object", "properties": {}}
                    ),
                )
            )
        game_id = str(g.get("id") or "") or None
        return cls(
            component=component,
            name=str(payload.get("name") or component),
            version=str(payload.get("version") or ""),
            game_id=game_id,
            game_name=str(g.get("name") or "") or game_id,
            sense=bool(provides.get("sense", False)),
            say=bool(provides.get("say", False)),
            mouth=bool(provides.get("mouth", False)),
            eye=eye,
            tools=tuple(tools),
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "component": self.component,
            "name": self.name,
            "version": self.version,
            "game": {"id": self.game_id, "name": self.game_name} if self.game_id else None,
            "sense": self.sense,
            "say": self.say,
            "mouth": self.mouth,
            "eye": self.eye,
            "tools": [t.name for t in self.tools],
        }


class PluginRegistry:
    """つながっているプラグインの名乗り。コンポーネント名(WSのパス)ごとに1つ。"""

    def __init__(self) -> None:
        self._plugins: dict[str, PluginInfo] = {}

    def register(self, info: PluginInfo) -> None:
        # 名乗り直したものは最後につないだ扱いにする(口は最後の1つがしゃべる)
        self._plugins.pop(info.component, None)
        self._plugins[info.component] = info

    def forget(self, component: str) -> PluginInfo | None:
        return self._plugins.pop(component, None)

    def get(self, component: str) -> PluginInfo | None:
        return self._plugins.get(component)

    def all(self) -> list[PluginInfo]:
        return list(self._plugins.values())

    def saying(self) -> list[str]:
        """返事を表示できる(say)プラグインのコンポーネント名。"""
        return [p.component for p in self._plugins.values() if p.say]

    def mouth(self) -> str | None:
        """しゃべる口。mouth を名乗ったうち最後につないだもの。声が重ならないよう1つだけ。"""
        mouths = [p.component for p in self._plugins.values() if p.mouth]
        return mouths[-1] if mouths else None

    def eyes(self) -> list[PluginInfo]:
        return [p for p in self._plugins.values() if p.eye is not None]

    def tools(self) -> list[ToolSpec]:
        """頭に見せるツール。同じ名前が2つあれば先に名乗ったほう。"""
        seen: dict[str, ToolSpec] = {}
        for p in self._plugins.values():
            for t in p.tools:
                seen.setdefault(t.name, t)
        return list(seen.values())

    def tool_owner(self, name: str) -> str | None:
        for p in self._plugins.values():
            if any(t.name == name for t in p.tools):
                return p.component
        return None

    def game_name(self, game_id: str | None) -> str | None:
        """ゲームIDに、プラグインが名乗った人向けの名前があれば返す。"""
        if game_id is None:
            return None
        for p in self._plugins.values():
            if p.game_id == game_id and p.game_name:
                return p.game_name
        return None
