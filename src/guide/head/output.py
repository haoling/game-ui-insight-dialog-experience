"""頭の出力の形と、壊れた出力の修復。

設計メモ「システムモデル(出力の補正)」の順に処理する。
1. (呼び出し側で)APIの構造化出力を使う
2. スキーマで検証し、通ればそのまま使う(stage 0)
3. コードで直す: コードブロックの囲みを外す、最初の {…} を取り出す、json_repair に通す(stage 3)
4. システムモデルに直させて、もう一度検証する(stage 4。設定したときだけ)
5. それでも通らなければ、そのターンは話さない(stage None、ok=False)
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal, cast

import json_repair
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator


def _json_object(v: Any) -> Any:
    """JSONの文字列で書かれたオブジェクトを dict にする。空文字や null は空の dict。

    構造化出力のスキーマで中身を決めていない object を渡すと、Gemini は必ず {} を返す
    (実機で watch / read_screen の引数がいつも空だった)。そこで引数と state_update は
    JSONの文字列で書かせ、ここで読む。オブジェクトのまま書くモデルもそのまま通す。
    """
    if v is None:
        return {}
    if isinstance(v, str):
        if not v.strip():
            return {}
        try:
            parsed: Any = json_repair.loads(v)  # pyright: ignore[reportUnknownMemberType]
        except Exception:
            return v  # dict ではないので検証で落ちる
        return cast(dict[str, Any], parsed) if isinstance(parsed, dict) else v
    return v


class ToolCall(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str
    arguments: dict[str, Any] = Field(default_factory=dict[str, Any])

    _parse_arguments = field_validator("arguments", mode="before")(_json_object)


class HeadOutput(BaseModel):
    """頭が返すJSON。コア層のプロンプトの「出力」と同じ形。"""

    model_config = ConfigDict(extra="ignore")

    speak: bool
    message: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list[ToolCall])
    state_update: dict[str, Any] = Field(default_factory=dict[str, Any])

    _parse_state_update = field_validator("state_update", mode="before")(_json_object)


HEAD_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "speak": {"type": "boolean"},
        "message": {"type": "string"},
        "tool_calls": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "arguments": {
                        "type": "string",
                        "description": "ツールの引数をJSONオブジェクトにした文字列",
                    },
                },
                "required": ["name", "arguments"],
            },
        },
        "state_update": {
            "type": "string",
            "description": (
                "goal / facts / progress の変更をJSONオブジェクトにした文字列。無ければ {}"
            ),
        },
    },
    "required": ["speak", "message", "tool_calls", "state_update"],
    "additionalProperties": False,
}
"""APIの構造化出力(response_format の json_schema)に渡すスキーマ。"""


RepairStage = Literal[0, 3, 4]
SystemRepair = Callable[[str], Awaitable[str]]
"""壊れた出力の文字列を受け取り、スキーマに当てはめ直した文字列を返す(システムモデル)。"""


@dataclass(frozen=True)
class Parsed:
    output: HeadOutput | None
    stage: RepairStage | None
    """0=そのまま通った、3=コードで直した、4=システムモデルで直した、None=直せなかった"""
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.output is not None


_FENCE_RE = re.compile(r"```(?:json|JSON)?\s*(.*?)```", re.DOTALL)


def _validate(raw: str) -> HeadOutput | None:
    try:
        return HeadOutput.model_validate_json(raw)
    except ValidationError:
        return None


def _validate_obj(obj: object) -> HeadOutput | None:
    if not isinstance(obj, dict):
        return None
    try:
        return HeadOutput.model_validate(obj)
    except ValidationError:
        return None


def _first_object(text: str) -> str | None:
    """最初の { から、括弧の対応が取れる } までを取り出す(文字列中の括弧は数えない)。"""
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    escaped = False
    for i in range(start, len(text)):
        c = text[i]
        if in_str:
            if escaped:
                escaped = False
            elif c == "\\":
                escaped = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return text[start:]  # 閉じていない。json_repair に任せる


def repair_by_code(raw: str) -> HeadOutput | None:
    """モデルを呼ばずに直す。直せなければ None。"""
    text = raw.strip()
    m = _FENCE_RE.search(text)
    if m:
        text = m.group(1).strip()
    candidate = _first_object(text) or text
    out = _validate(candidate)
    if out is not None:
        return out
    try:
        obj = json_repair.loads(candidate)  # pyright: ignore[reportUnknownMemberType]
    except Exception:
        return None
    return _validate_obj(obj)


async def parse_head_output(raw: str, system_repair: SystemRepair | None = None) -> Parsed:
    out = _validate(raw)
    if out is not None:
        return Parsed(out, 0)
    out = repair_by_code(raw)
    if out is not None:
        return Parsed(out, 3)
    if system_repair is not None:
        try:
            fixed = await system_repair(raw)
        except Exception as e:
            return Parsed(None, None, f"system model failed: {e!r}")
        out = _validate(fixed) or repair_by_code(fixed)
        if out is not None:
            return Parsed(out, 4)
    return Parsed(None, None, "head output did not match the schema")


SYSTEM_REPAIR_PROMPT = (
    "あなたは整形係です。与えられた文を次のJSONスキーマに当てはめて、JSONだけを返してください。"
    "message の文面は一字一句変えないでください。口調や内容を直してはいけません。\n"
    + json.dumps(HEAD_OUTPUT_SCHEMA, ensure_ascii=False)
)
