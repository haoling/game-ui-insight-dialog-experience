# GUIDE Sense(Minecraft / NeoForge クライアントMod)

ゲームを読むだけのクライアント専用Modです。サーバーには入れません。他人のサーバーでも、サーバーを入れ替えても同じように動きます。操作や送信は一切しません。

出力は2つあり、設定でそれぞれオン/オフできます。

| 出力 | 既定 | 中身 | 使い道 |
| --- | --- | --- | --- |
| 感覚器(ハブ) | オン | `game.log` の封筒を神経のハブへWebSocketで送る | 状態ストアに入り、死亡や進捗で頭が話すきっかけになる。VLMを使わない精度の高い感覚器 |
| 正解の記録 | オフ | 同じ出来事と詳しい状態を `guide/truth/*.jsonl` に書く | 画面読み取りの正解。画面分類の例画像へのラベル付け、VLMの採点、回帰テスト |

このModは GUIDE のプラグイン([docs/plugins.md](../../docs/plugins.md))の実例でもあります。ハブにつなぐたびに `plugin.hello` で「Minecraft の感覚器」と「返事の表示(チャット欄)」を名乗ります。

封筒の `ts` はゲームPCの時計(UTC、ミリ秒)です。目が画面キャプチャに付ける時刻と同じ時計なので、フレームの時刻で「そのとき画面に何が出ていたか」を引けます(神経側の `guide.truth.Truth`)。

## 対応バージョン

Minecraft 1.21.1 / NeoForge 21.1。別の版で使うときは `gradle.properties` の版を変えてビルドし直します(APIが変わっていればコードも直します)。

## 入れ方

1. GitHub Actions の CI の `mod-minecraft` ジョブの成果物 `guide_sense-minecraft` から `guide_sense-<版>.jar` を取る(手元でビルドするなら `./gradlew build` で `build/libs/` にできる)
2. ゲームのフォルダの `mods/` に置く。Modrinth App なら `%APPDATA%\ModrinthApp\profiles\<プロファイル>\mods\`(例 Fei-Yen2026)
3. 起動すると `config/guide_sense-client.toml` ができる

## 設定(`config/guide_sense-client.toml`)

| キー | 既定 | 内容 |
| --- | --- | --- |
| `hub.enabled` | `true` | ハブへ送る。正解の評価中は `false` にして、頭や状態ストアに流さない |
| `hub.url` | `ws://127.0.0.1:8765/ws/mod` | ハブのWebSocket。神経を別のマシンで動かすならそのアドレス |
| `hub.sessionId` | `main` | 送り先のセッション |
| `hub.token` | 空 | 神経の合言葉(`GUIDE_TOKEN`)。神経に設定してあるときだけ同じものを書く |
| `hub.host` | 空(PCのホスト名) | 封筒の `source`(`mod@ホスト`) |
| `hub.chatPrefix` | `]` | この文字列から始めたチャットは、サーバーに送らずGUIDEに話しかける(空なら `/guide` だけ) |
| `hub.stateIntervalTicks` | `20`(1秒) | プレイヤーの状態を送る最短間隔。変わったときだけ送る(頭の見張りが値の通り過ぎに気づけるよう短め) |
| `truth.enabled` | `false` | 正解を記録する |
| `truth.intervalTicks` | `5`(0.25秒) | 詳しい状態を書く間隔。出来事はその場で書く |

ハブにつながらないときは、間隔を伸ばしながらつなぎ直します。つながらない間の出来事は古いものから捨てます(ゲームは止まりません)。

## 送るもの(`payload.kind`)

kind は神経の latest.log 読み取り(`src/guide/games/minecraft.py`)と揃えてあります。IDはレジストリID(`mekanism:steel_ingot` など)で、ゲームの言語設定に左右されません。読み取りと突き合わせやすいよう、表示名(`name`)も添えます。

| kind | いつ | 主な data |
| --- | --- | --- |
| `mod.hello` | ワールドに入ったとき | `version`(MC)、`neoforge`、`mods`(Mod数) |
| `session.user` | 同上 | `player`、`uuid` |
| `server.connect` / `world.load` | 同上 | `host`・`port`・`name` / `world`(シングル) |
| `player.joined` / `player.left` | 参加・退出 | `player` |
| `world.stop` | ワールドを出たとき | |
| `death` | 死亡 | `player`、`message`、`key`(`death.attack.mob` など)、`pos`、`dimension`、`via`(`death_screen` / `chat`) |
| `advancement` | 進捗の達成 | `player`、`id`(`minecraft:story/smelt_iron` など)、`title`、`category` |
| `chat` / `system` | チャット欄 | `player`・`message` / `message`・`key` |
| `screen.open` / `screen.close` | 画面の出入り | `class`、`title`、`menu`(コンテナのメニューID)、`slots`(コンテナの中身) |
| `look.request` | Shift+スクショキー(既定 Shift+F2) | `screen`(そのとき開いていた画面)。スクショは撮らない |
| `player.state` | 状態 | 座標・ディメンション・バイオーム・体力・満腹度・経験値・ゲームモード・持ち物・視線の先 |

正解の記録にだけ書くもの: 詳しい `player.state`(小数の座標・向き・インベントリ全体・装備・効果・開いている画面)、`overlay`(アクションバー)、`advancement.chat`(自分の進捗の告知。進捗そのものは `advancement` で出る)。

自分の進捗は、チャットの告知ではなく達成状況の見比べで拾います。告知を切ったサーバーでも取れます。自分の死亡は死亡画面とチャットのうち先に来た方で1回だけ出します。

## ゲーム内から話しかける

チャット欄で `/guide <文>`(例 `/guide 鉄はどこに多い?`)と打つと、サーバーには送らずに GUIDE へ話しかけます。`/guide` はクライアント側のコマンドなので、サーバーには届きません。神経へは、ダッシュボードの「話しかける」欄と同じく PTT押下 → PTT離す → 文字起こし確定 の3つで送ります。頭の返事は、口(スマホ)で読み上げるのと同時に、自分のチャット欄にだけ「[GUIDE] …」と出ます。他のプレイヤーには見えません。

`]` から始めたチャット(例 `]鉄はどこ?`)も GUIDE への話しかけになります。日本語入力のまま打った `］` や `」` でも大丈夫です。この印は `hub.chatPrefix` で変えられ、空にすると `/guide` だけになります。`@` はメンションなど他のプレイヤーへのチャットに使われることがあるので、避けてください。神経につながっていないときは、送らずに「届きません」と出します。

## 「今の画面を見て」(Shift+スクショキー)

ハブにつながっているとき、Shift+スクショキー(既定 Shift+F2)を押すと、スクショを撮らずに `look.request` を送ります。チャット欄に「[GUIDE] 観察係に見せます」と出ます。神経は画面の目にその場で1枚撮らせ(変化が無くても撮る)、観察係が予算の待ちをせず最優先で見て、結果を必ず頭に渡します。キーはゲームのスクショキーの設定に従います。Shift無しのスクショキーはふつうのスクショです。`hub.enabled = false` のときも、ふつうのスクショになります。

## 読めないもの

マルチプレイでは、サーバーがクライアントに送ってこない情報は読めません。たとえば、開いていない機械の中身や処理の進み具合です。機械のGUIを開いている間は、スロットの中身は `screen.open` / 正解の記録の `screen.slots` に出ます(ゲージの数値はまだ出していません)。

## 開発

```sh
./gradlew build                         # ビルドとテスト(build/libs/ に jar)
./gradlew runServer                     # 動作確認用サーバー(run-server/。Modはクライアント専用なので読み込まれない)
./gradlew runClient -PquickPlay=localhost:25565   # 起動してすぐそのサーバーに入る
```

アクセストランスフォーマー(`src/main/resources/META-INF/accesstransformer.cfg`)で、死亡画面の死因と進捗の達成状況を読んでいます。
