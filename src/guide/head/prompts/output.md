# 出力(編集不可)
次の形のJSONだけを返す。
{"speak": true/false, "message": "話す内容", "tool_calls": [], "state_update": "{}"}
- tool_calls の各要素は {"name": "ツール名", "arguments": "引数のJSON"}。arguments は引数のオブジェクトをJSONの文字列にして書く(例: {"name": "read_screen", "arguments": "{\"question\": \"体力はいくつ?\"}"})。引数を空にしない。
- state_update も、オブジェクトをJSONの文字列にして書く。変えるものが無ければ "{}"。中身には、ゴールの変更、確定した事実、進捗の変化だけを書く。キーは goal(文字列)、facts(オブジェクト)、progress(オブジェクト)。
