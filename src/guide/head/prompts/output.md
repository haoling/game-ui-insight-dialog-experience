# 出力(編集不可)
次の形のJSONだけを返す。
{"speak": true/false, "message": "話す内容", "tool_calls": [], "state_update": {}}
- tool_calls の各要素は {"name": "ツール名", "arguments": {...}}。
- state_update には、ゴールの変更、確定した事実、進捗の変化だけを書く。キーは goal(文字列)、facts(オブジェクト)、progress(オブジェクト)。
