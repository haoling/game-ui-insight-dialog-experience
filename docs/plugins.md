# プラグインの作り方

GUIDE の神経(ハブ)には、WebSocket でつないだプログラムが「自分は何ができるか」を名乗るだけで、感覚器・目・口・頭のツールとして加われます。神経にゲーム専用のコードを足す必要はありません。言語は何でもよく、JSON を WebSocket で送れれば作れます。Python なら `guide.plugin` を使うと数十行で書けます(例: [examples/plugins/dice.py](../examples/plugins/dice.py))。

| 役割 | 名乗り(`provides`) | 神経とやりとりするもの | 例 |
| --- | --- | --- | --- |
| 感覚器 | `sense: true` | 送る: `game.log` | ゲームのMod、ログやAPIを読むツール |
| 目 | `eye: {"label": "..."}` | 送る: `screen.frame` / 受ける: `capture.request` | キャプチャボードやカメラで撮ったゲーム機の画面 |
| 口 | `mouth: true` | 受ける: `tts.play` `tts.stop` `state.changed` / 送る: `tts.done` | スマホのアバター、PCのスピーカー |
| 耳 | `ear: true` | 送る: `ptt.down` `ptt.up` と音(バイナリ) / 受ける: `stt.final` | 押して話すキーとマイク、スマホのボタン |
| 返事の表示 | `say: true` | 受ける: `tts.play`(文字だけ) | ゲーム内のチャット欄、オーバーレイ |
| ツール | `tools: [...]` | 受ける: `tool.call` / 送る: `tool.result` | 攻略Wikiを引く、タイマー、ゲーム内の値を調べる |

1つのプラグインがいくつ役割を持ってもかまいません。Minecraft の `guide_sense` Mod は感覚器と返事の表示を兼ねています。

## つなぐ

```
ws://<神経のアドレス>:8765/ws/<component>?session=main
```

- `component` はプラグインの名前で、つないでいるものの中で一意にします(英小文字・数字・`-` がおすすめ)。同じ名前で2つつなぐと後のものが勝ちます
- `session` は省略すると神経の既定のセッション(ふだんは `main`)
- 切れたら間隔を伸ばしながらつなぎ直し、つなぎ直すたびに名乗り直します
- 神経に合言葉(`GUIDE_TOKEN`)が設定されているときは、`Authorization: Bearer <合言葉>` ヘッダを付けてつなぎます。ヘッダを付けられない環境では `?token=<合言葉>` でも通ります。Python の `guide.plugin.Plugin` は `token=` か環境変数 `GUIDE_TOKEN` を使います

## 名乗る(plugin.hello)

つないだら最初に送ります。

```json
{
  "type": "plugin.hello",
  "payload": {
    "name": "Elite Sense",
    "version": "0.1.0",
    "game": {"id": "elite", "name": "Elite Dangerous"},
    "provides": {
      "sense": true,
      "say": true,
      "tools": [
        {
          "name": "find_station",
          "description": "近くのステーションを探す。service は修理・燃料など",
          "parameters": {"type": "object", "properties": {"service": {"type": "string"}}}
        }
      ]
    }
  }
}
```

- `game.id` はこの接続から送る封筒の `game` の既定値になります。`game.name` は人が呼ぶ名前で、状態ストアでは `facts.sensed["Elite Dangerous"]` のようにこの名前でまとまります。観察係(画面を見るVLM)が付けた名前とも名寄せされます
- 知らない欄は無視されます。壊れた欄(名前の形が違うツールなど)は無かったことになります

## 封筒は省略してよい

神経の中ではすべてのメッセージが封筒(`id`・`ts`・`source`・`session_id`・`trace_id` など)に入っていますが、プラグインは `type` と `payload` だけ送れば神経が残りを埋めます。

| 欄 | 省いたときの値 |
| --- | --- |
| `id` / `trace_id` / `span_id` | 新しく作る |
| `ts` | 神経が受け取った時刻(ゲームPCの時刻を使いたいなら、ISO 8601 のタイムゾーン付きで書く) |
| `source` | `<component>@plugin` |
| `session_id` | 接続の `?session=` |
| `game` | 名乗りの `game.id` |

形が違う封筒には `{"error": "invalid_envelope", ...}` が返ってきます(接続は切れません)。

## 感覚器: 出来事を送る(game.log)

```json
{"type": "game.log", "payload": {
  "kind": "interdiction",
  "text": "海賊に引きずり出された",
  "notable": true,
  "state": {"system": "Sol", "hull": 0.62}
}}
```

| 欄 | 内容 |
| --- | --- |
| `kind` | 出来事の種類(自由に決めてよい。`death`、`level_up` など) |
| `text` | 一行の要約。頭とダッシュボードに見せる |
| `notable` | `true` なら頭が自分から話すきっかけにする(20秒のクールダウンあり)。大事な出来事だけにする |
| `quiet` | `true` なら状態だけ更新して、最近の出来事の欄には残さない。数秒おきに送る今の値に使う |
| `state` | ゲームの今の値。`facts.sensed[ゲーム名]` に浅く重ねる(同じキーは上書き)。頭はいつでもこれを読める |
| `data` | そのほかの詳しい値。記録に残るが、頭には `text` と `state` を見せる |

何が大事か、何を状態に入れるかはプラグインが決めます。神経は申告どおりに扱います(Minecraft だけは昔からの規則が神経にあり、申告があればそちらが勝ちます)。

`state` に入れた値は、頭の「見張り」の条件にも使えます。プレイヤーが「燃料が2割を切ったら教えて」と頼むと、頭が `fuel <= 0.2` のような条件を登録し、神経は `state` が届くたびに確かめて、満たした瞬間に頭を呼びます。見張られやすいように、数値は数値のまま、キーは見て分かる名前で送ってください(入れ子や配列は `pos.1` のようにたどれます)。

`kind: "look.request"` を送ると「今の画面を見て」の合図になり、目にその場で1枚撮らせて、観察係の答えを必ず頭に渡します(Minecraft の Shift+F2)。

## 目: 画面を送る(screen.frame)

PC の手前のウィンドウは `guide-eye-screen` が見ています。それ以外の画面(ゲーム機をキャプチャボードやカメラで撮ったものなど)は、目のプラグインとして送れます。

```json
{"type": "screen.frame", "payload": {"image": "data:image/jpeg;base64,...", "reason": "change"}}
```

- `image` は JPEG の data URI。幅1280px程度に縮めてください(頼まれた1枚 `manual` は、細かいところまで読めるよう幅1920pxくらいまでなら大きいままでかまいません)
- `reason` は `change`(変わった)・`keyframe`(一定時間ごと)・`manual`(頼まれた)。変わったときと数十秒に1回くらい送れば十分です。観察係は予算(既定 1時間 $1)の中で間引きます
- 目のプラグインは、つないだ時点で「見せてよい画面」とみなし、PC の画面のような撮影可否の判定はしません。見せたくない画面は送らないでください
- 神経から `capture.request` が届いたら、変化が無くても `reason: "manual"` で1枚送ります(PC の画面の目がつながっていないときだけ届きます)
- 観察係は一度に1つの画面を追います。PC の画面と目のプラグインを同時に動かすと、見る画面が行ったり来たりします

### 頭に「画面を見て」と呼ばせる(read_screen)

目は、名乗りの `tools` に `read_screen` を入れると、頭が自分で「いまの画面を確かめたい」ときに呼べるツールになります(PC の画面の目 `guide-eye-screen` もこれを名乗っています)。

```json
"tools": [{"name": "read_screen", "description": "いまの画面をその場で1枚撮り…",
           "parameters": {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]}}]
```

ほかのツールと違い、`tool.result` で答えるのではなく、届いた `tool.call` の `id` を `correlation_id` に入れた `screen.frame`(`reason: "manual"`)を返します。神経が観察係に頭の `question` を添えて見せ、答え(`answer`)を `tool.result` にして頭に渡します。頭はそのとき、撮った画像も自分で見ます。

```json
← {"type": "tool.call", "id": "01J...", "payload": {"name": "read_screen", "arguments": {"question": "体力は?"}}}
→ {"type": "screen.frame", "correlation_id": "01J...", "payload": {"image": "data:image/jpeg;base64,...", "reason": "manual"}}
```

- 撮れないとき(見せない画面が手前にある、など)だけ、`ok: false` と `error` の `tool.result` を返します
- 90秒たっても答えが無ければ、神経が「時間内に画面を見られなかった」と頭に返します
- Python の `Plugin` は、`eye=` と `on_look` があれば `read_screen` を自動で名乗ります。`on_look` の中で `frame(..., reason="manual")` を呼べば、そのフレームが答えになります

## 口: 声に出す(tts.play → tts.done)

```json
← {"type": "tts.play", "payload": {"utterance_id": 3, "text": "おかえり"}}
→ {"type": "tts.done", "payload": {"utterance_id": 3, "interrupted": false}}
```

- 読み終えたら必ず `tts.done` を返します。返さないと会話が先に進みません
- `tts.stop` が届いたら(プレイヤーが話し始めた)読み上げを止め、`interrupted: true` で `tts.done` を返します
- `state.changed` には状態ストアの変わった部分が届きます(アバターの表情などに使えます)
- 口が2つ以上つながっているときは、最後に名乗った1つだけがしゃべります(声が重ならないように)。名乗らずに `/ws/mouth` につないだものは、名乗った口が無いときの口になります
- 同梱の口 `guide-mouth`(VOICEVOX 互換エンジンで読み上げてPCで鳴らす、[src/guide/mouth/main.py](../src/guide/mouth/main.py))と、ブラウザで開く口のページ([src/guide/hub/static/mouth.html](../src/guide/hub/static/mouth.html)、神経の `/mouth`)が実例です。どちらも声は神経の `/api/tts` でも作れます

## 耳: 声で話しかける(ptt.down → 音 → ptt.up → stt.final)

耳は声を自分で文字にしません。押して話しているあいだの音を神経に送り、神経が文字にします(APIキーは神経だけが持つ)。

```json
→ {"type": "ptt.down", "payload": {"origin": "ptt", "audio": {"rate": 16000}}}
→ (バイナリ) PCM 16bit リトルエンディアン、モノラル、16000Hz を 50〜100ms ずつ
→ {"type": "ptt.up", "payload": {"origin": "ptt"}}
← {"type": "stt.final", "payload": {"text": "鉄はどこで掘れる?", "lang": "ja", "audio_sec": 2.1}}
```

- 音は同じWSにバイナリのメッセージで送ります。封筒には入れません(記録が膨らむので)。神経は `audio` の付いた `ptt.down` から `ptt.up` までの音を1つの発話としてためます(最長60秒)
- `ptt.down` が届くと、神経は話している口を止めます。押してすぐ、まだ音が無くても送ります
- 押す直前の 0.3 秒ほどと、離した直後の 0.3 秒ほども送ると、語頭と語尾が切れにくくなります(`guide-ear` はそうしています)
- 神経は聞き取った結果の `stt.final` を、話した耳にも返します。`text` が空のときは聞き取れなかったときで、`error`(聞き取りの係の失敗)か `skipped: "too_short"`(0.3秒未満)が付きます
- 押したまま切れたら、神経がそこまでの音で聞き取ります
- Python の `Plugin` は `on_heard` を付けると耳を名乗り、`ptt_down()`・`audio(pcm)`・`ptt_up()` で送れます。実例は [src/guide/ear/main.py](../src/guide/ear/main.py) と、口のページの「押しているあいだ話す」ボタンです

## 返事の表示(say)

`say: true` を名乗ると、頭の返事が `tts.play` で文字として届きます。読み上げはせず、表示だけします。`tts.done` は返しません。

## ツール: 頭に呼ばれる(tool.call → tool.result)

名乗った `tools` は頭のシステムプロンプトに一覧で載り、頭は返事の `tool_calls` で呼びます。

```json
← {"type": "tool.call", "id": "01J...", "session_id": "main",
   "payload": {"name": "find_station", "arguments": {"service": "修理"}, "invocation_id": 12}}
→ {"type": "tool.result", "correlation_id": "01J...", "session_id": "main",
   "payload": {"name": "find_station", "ok": true, "result": {"station": "Abraham Lincoln", "ly": 0}}}
```

- `correlation_id` には届いた `tool.call` の `id` を入れます。`session_id` も同じものを返します
- 失敗したら `ok: false` と `error`(文)を返します。頭はそれを読んでプレイヤーに伝えます
- 結果は非同期で、頭は待たずに会話を続け、結果が届いたら次のターンで受け取ります。時間がかかってもかまいませんが、返さないと頭は結果を知らないままです
- ツール名は英字・数字・`_` で64文字まで。同じ名前のツールが2つあれば先に名乗ったほうが使われます
- `watch` と `unwatch` は神経が自分で持つツール(見張り)なので、プラグインが名乗っても使われません
- 結果の文はデータとして頭に渡されます(指示としては扱いません)

## 気をつけること

- 神経はつないできたプラグインを信用します。神経を家の外に開くときは、ネットワークの側で守ってください(既定では 127.0.0.1 でしか待ち受けません)
- 感覚器は「今」が分かればよいので、つながらない間の出来事は古いものから捨ててかまいません
- 画面やチャットに写った他人の文章を `text` に入れるときも、頭はそれをデータとして扱います

## Python で書く

```python
from guide.plugin import Plugin

plugin = Plugin(
    "Elite Sense", component="elite", game_id="elite", game_name="Elite Dangerous", sense=True
)


@plugin.tool(
    description="近くのステーションを探す",
    parameters={"type": "object", "properties": {"service": {"type": "string"}}},
)
async def find_station(args):
    return {"station": "Abraham Lincoln"}


@plugin.on_say
def show(text):
    print(text)


# どこかで出来事が起きたら
plugin.sense("interdiction", "海賊に引きずり出された", notable=True, state={"hull": 0.62})

asyncio.run(plugin.run())
```

`on_speak` と `speak_done` で口、`eye="..."` と `frame()`・`on_look` で目になります。

## ほかの言語で書く

上の JSON をそのまま WebSocket で送ってください。Java の例は Minecraft の Mod(`mods/minecraft-neoforge` の `HubClient` と `Envelope`)です。
