from guide.head import HeadOutput, parse_head_output, repair_by_code

GOOD = '{"speak": true, "message": "こんにちは", "tool_calls": [], "state_update": {}}'


async def test_valid_output_passes_as_is() -> None:
    p = await parse_head_output(GOOD)
    assert p.stage == 0
    assert p.output == HeadOutput(speak=True, message="こんにちは")


async def test_code_fence_and_chatter_are_stripped() -> None:
    raw = "はい、どうぞ。\n```json\n" + GOOD + "\n```\n以上です"
    p = await parse_head_output(raw)
    assert p.stage == 3
    assert p.output is not None
    assert p.output.message == "こんにちは"


async def test_first_object_is_taken_even_with_braces_in_strings() -> None:
    raw = 'ok {"speak": true, "message": "かっこ}は大丈夫", "tool_calls": []} おまけ {"x": 1}'
    p = await parse_head_output(raw)
    assert p.stage == 3
    assert p.output is not None
    assert p.output.message == "かっこ}は大丈夫"


async def test_trailing_comma_and_missing_close_are_repaired() -> None:
    assert repair_by_code('{"speak": false, "message": "",}') == HeadOutput(speak=False)
    out = repair_by_code('{"speak": true, "message": "途中で切れ')
    assert out is not None
    assert out.speak is True


async def test_missing_optional_fields_get_defaults() -> None:
    p = await parse_head_output('{"speak": false}')
    assert p.stage == 0
    assert p.output == HeadOutput(speak=False, message="", tool_calls=[], state_update={})


async def test_unrepairable_output_is_not_ok() -> None:
    p = await parse_head_output("ごめんなさい、JSONは出せません")
    assert not p.ok
    assert p.stage is None
    assert p.error


async def test_system_model_is_used_only_when_code_fails() -> None:
    calls: list[str] = []

    async def repair(raw: str) -> str:
        calls.append(raw)
        return '{"speak": true, "message": "' + raw + '"}'

    p = await parse_head_output(GOOD, repair)
    assert p.stage == 0
    assert calls == []

    p = await parse_head_output("そのまま写して", repair)
    assert p.stage == 4
    assert p.output is not None
    assert p.output.message == "そのまま写して"
    assert calls == ["そのまま写して"]


async def test_system_model_failure_is_reported() -> None:
    async def repair(raw: str) -> str:
        raise RuntimeError("down")

    p = await parse_head_output("壊れた", repair)
    assert not p.ok
    assert p.error is not None
    assert "down" in p.error


async def test_tool_calls_are_parsed() -> None:
    raw = (
        '{"speak": true, "message": "読むね", '
        '"tool_calls": [{"name": "read_screen", "arguments": {"tile": 3}}]}'
    )
    p = await parse_head_output(raw)
    assert p.output is not None
    assert p.output.tool_calls[0].name == "read_screen"
    assert p.output.tool_calls[0].arguments == {"tile": 3}


async def test_arguments_and_state_update_may_be_json_strings() -> None:
    """Gemini は中身を決めていない object に必ず {} を返すので、JSONの文字列で書かせる。"""
    import json as _json

    from guide.head.output import HEAD_OUTPUT_SCHEMA, parse_head_output

    raw = _json.dumps(
        {
            "speak": True,
            "message": "わかった",
            "tool_calls": [
                {
                    "name": "watch",
                    "arguments": '{"text": "y20で教えて", "when": '
                    '[{"path": "pos.1", "op": "<=", "value": 20}]}',
                },
                {"name": "read_screen", "arguments": ""},
            ],
            "state_update": '{"goal": "y20まで降りる"}',
        }
    )
    parsed = await parse_head_output(raw)
    assert parsed.stage == 0 and parsed.output is not None
    calls = parsed.output.tool_calls
    assert calls[0].arguments["when"][0]["value"] == 20
    assert calls[1].arguments == {}
    assert parsed.output.state_update == {"goal": "y20まで降りる"}
    dumped = parsed.output.model_dump(mode="json")
    assert dumped["tool_calls"][0]["arguments"]["text"] == "y20で教えて"
    items = HEAD_OUTPUT_SCHEMA["properties"]["tool_calls"]["items"]
    assert items["properties"]["arguments"]["type"] == "string"
