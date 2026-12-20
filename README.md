# GUIDE — Game UI Insight & Dialog Experience

ゲームをプレイしている人のそばで、画面とゲームのログから状況をつかみ、声で話しかけるAIコンパニオン。

- 目(ゲームPC):画面キャプチャ、差分、画面分類、ログ監視
- 神経(自宅サーバ):イベントハブ、状態ストア、ターン制御、プロンプト組み立て
- 頭(クラウドLLM):会話とキャラクター
- 口(スマホ):VRMアバター、音声再生

設計メモ: 別途 Claude Doc で管理しています。

感覚器・目・口・頭のツールは、どれもプラグインとして誰でも足せます。神経にWebSocketでつないで「何ができるか」を名乗るだけで、神経にゲーム専用のコードは要りません。作り方は [docs/plugins.md](docs/plugins.md)、いちばん小さい例は [examples/plugins/dice.py](examples/plugins/dice.py) です。

## 最小構成

ゲームを動かしているWindows 1台と、Android 1台で動くことを目標にしています。自宅サーバやローカルGPUは、あれば使う扱いです。

## 神経の動かし方

神経は次のどれでも動きます。

| 構成 | 向いている人 | 起動 |
| --- | --- | --- |
| ゲームPC(Windows)に同居 | 最小構成。Windows 1台+Android 1台 | `uv run guide-nerve` |
| Docker / docker compose | 別のマシンで動かしたい人 | `docker compose up -d` |
| Kubernetes | 自宅k8sがある人 | `Dockerfile` のイメージを使う |

設定は環境変数で渡します。起動したフォルダに `.env` があれば自動で読みます(`.env.example` をコピーして使います。すでに設定されている環境変数のほうが優先です)。

| 変数 | 既定 | 内容 |
| --- | --- | --- |
| `GUIDE_HOST` | `127.0.0.1`(Dockerでは `0.0.0.0`) | 待ち受けるアドレス |
| `GUIDE_PORT` | `8765` | 待ち受けるポート |
| `GUIDE_TOKEN` | 未設定 | 合言葉。設定すると、知っているものだけがつなげる(`/healthz` を除く)。別のPCからつなぐときは設定する |
| `GUIDE_RECORD_DIR` | 未設定(Dockerでは `/data/recordings`) | 指定するとイベントをJSONLに記録する |
| `GUIDE_DB` | `guide.db`(Dockerでは `/data/guide.db`) | 状態ストアのSQLiteファイル。神経を再起動しても続きから始まる |
| `GUIDE_ENV_FILE` | `.env` | 起動時に読む `.env` の場所 |
| `GUIDE_DEBUG` | 未設定 | `1` でダッシュボードからのイベント発行を有効にする(開発用) |
| `GUIDE_HEAD` | `fake` | 頭の実装。`fake`(決まった返事をする偽物)か `openai`(OpenAI互換API) |
| `GUIDE_HEAD_BASE_URL` | `https://openrouter.ai/api/v1` | OpenAI互換APIの接続先 |
| `GUIDE_HEAD_API_KEY` | 未設定 | APIキー |
| `GUIDE_HEAD_MODEL` | 未設定 | 頭のモデル(`openai` のとき必須。例 `google/gemini-2.5-flash`)。画像を読めるモデルにする(頼まれた画面は頭が自分で見るため) |
| `GUIDE_HEAD_STRUCTURED` | `1` | `1` で構造化出力(JSONスキーマ指定)を使う。対応していないモデルは `0` |
| `GUIDE_SYSTEM_MODEL` | 未設定 | 指定すると、頭の出力が壊れていたときに同じ接続先のこのモデルで直す |
| `GUIDE_HEAD_CACHE` | `auto` | プロンプトキャッシュの区切り(`cache_control`)。`auto` は Claude にだけ付ける(Gemini・OpenAI は付けなくても先頭が揃えば暗黙に効く)。`on` で必ず付ける、`off` で付けない |
| `GUIDE_HEAD_REASONING` | 未設定 | 頭の考える量(`none` / `minimal` / `low` / `medium` / `high`)。OpenRouter の `reasoning.effort` として送る。未設定ならモデルの既定 |
| `GUIDE_GAME_PROFILE_FILE` / `GUIDE_CHARACTER_FILE` / `GUIDE_ADVANCED_FILE` | 未設定 | プロンプトの層2〜4の文面を書いたファイル |

OpenRouterで試す例:

```sh
GUIDE_DEBUG=1 GUIDE_HEAD=openai GUIDE_HEAD_API_KEY=sk-or-... GUIDE_HEAD_MODEL=google/gemini-2.5-flash uv run guide-nerve
```

## Windows でまとめて起動する(ランチャー)

神経・画面の目・Minecraft のログの目・プラグインを、設定から起動・停止まで画面でまとめて扱えます。

1. GitHub の「Code → Download ZIP」でこのリポジトリを落として、好きな場所に展開します(git があれば clone でもかまいません)
2. 展開したフォルダの `guide.cmd` をダブルクリックします。[uv](https://docs.astral.sh/uv/) が入っていなければ、その場で入れるか聞かれます(公式の手順で入れます。Python も uv が用意します)。はじめての起動は必要なものをダウンロードするので数分かかります
3. ブラウザに「GUIDE ランチャー」の画面が開きます。「設定」でAIのAPIキーやモデル、起動するもの(神経・画面の目・Minecraft のログの目・プラグイン)を選んで「保存」し、「全部起動」を押します

- 画面は `http://127.0.0.1:8760/`(使われていれば次の番号)で、このPCからしか開けません。起動するたびに変わる鍵が付いたアドレスで開くので、閉じてしまったら黒い窓に出ているアドレスを開き直します
- 「動かす」では、それぞれの状態(動いている・落ちた・起動し直し待ち)と出力が見られ、1つずつ起動・停止・起動し直しができます。神経が動いていれば「ダッシュボードを開く」で会話の画面を開けます
- 設定は `.env` と `guide-launch.toml` に保存します(手で書いてもかまいません。`.env` の注釈や画面に出ない行は残ります)。動いているものは、起動し直すと新しい設定になります。Windows の環境変数で同じ設定をしていると、そちらが勝ちます(画面にそう出ます)
- 2回目からは、開くとすぐ前回の設定で起動します(「開いたらすぐ起動する」で切り替え)
- 落ちたものは、間隔を伸ばしながら(最長60秒)起動し直します
- 画面の「終了」、黒い窓で Ctrl+C、黒い窓を閉じる、のどれでも全部止まります。神経は最後に止め、状態ストアを閉じてから終わります
- 画面なしで窓だけで動かすなら `guide.cmd --no-ui`(ほかのOSでは `uv run --extra screen guide-launch --no-ui`)。`--list` は起動するコマンドを表示するだけで終わります

プラグインは「プラグインを足す」で、名前とコマンドを書きます。コマンドの先頭の `python` はランチャーと同じ Python(uv の環境)になり、`{hub}` は神経のアドレスに置き換わります。空白を含むパスは `"..."` でくくります。Python 以外のプラグインも実行ファイルのパスを書けば起動できます。`guide-launch.toml` に直接書くなら次の形です(書き方は `guide-launch.example.toml`)。

```toml
[[process]]
name = "dice"
command = ["python", "examples/plugins/dice.py", "--hub", "{hub}"]
```

## 目・口・神経を別のPCで動かす

神経・目(ログの目、画面の目、Mod)・ダッシュボードは、すべてネットワーク越しにつながります。ゲームPCで動かすのは目とModだけにして、神経は別のPC(自宅サーバ、別のWindows、Docker、k8s)に置けます。チャットの画面(ダッシュボード)は、どのPCのブラウザからでも神経のアドレスを開けば使えます。

神経のPC:

```sh
# .env に書いてもよい。合言葉は長めの適当な文字列にする
GUIDE_HOST=0.0.0.0 GUIDE_TOKEN=好きな合言葉 uv run guide-nerve
```

起動すると、ほかのPCから開くアドレスがログに出ます。`GUIDE_HOST=0.0.0.0` で `GUIDE_TOKEN` が空のときは警告が出ます(同じネットワークの誰でも、ダッシュボードやゲーム画面のフレームを見たり、頭を呼んで課金したりできてしまうため)。Docker(`docker compose up -d`)は最初から `0.0.0.0` で待ち受けるので、`.env` に `GUIDE_TOKEN` だけ書きます。Windows で動かすときは、初回にファイアウォールの許可を聞かれたら「プライベート ネットワーク」を許可します。

ゲームPC(目):

```sh
# 神経のアドレスと同じ合言葉を渡す。ゲームPCの .env に書いておけば毎回は要らない
uv run guide-eye-minecraft --hub ws://192.168.1.10:8765 --token 好きな合言葉
uv run --extra screen guide-eye-screen --hub ws://192.168.1.10:8765 --token 好きな合言葉
```

Mod は `config/guide_sense-client.toml` の `hub.url` を `ws://192.168.1.10:8765/ws/mod`、`hub.token` を同じ合言葉にします。

チャットの画面(どのPCのブラウザからでも):

1. `http://192.168.1.10:8765/dashboard?token=好きな合言葉` を一度開く
2. 合言葉はブラウザのクッキーに入り、アドレス欄からは消えます。そのブラウザでは次から `http://192.168.1.10:8765/dashboard` だけで開けます

- 自宅の外から使うなら、神経をそのまま公開せず、HTTPSのリバースプロキシ(Traefik など)の後ろに置いて `wss://` でつなぎます。合言葉は暗号化されずに流れるので、`ws://` は家のネットワークの中だけにします
- 画面の目は、ゲームPCで開いたダッシュボードを撮りません(タイトルで見分けるので、神経がどのPCにあっても同じです)
- 目とModは同じゲームPCの時計で時刻を付けるので、神経のPCと時計が少しずれていても、出来事の前後関係はくずれません

## Minecraft のログを流す

ゲームPCで「目」を動かすと、Minecraft の `latest.log` を追いかけて、分かる行を `game.log` イベントとして神経へ送ります。Modを入れる必要はありません(NeoForge のModパックでもバニラでも同じです)。

```sh
uv run guide-eye-minecraft --log "C:\Users\you\curseforge\minecraft\Instances\<パック>\logs\latest.log"
```

- `--log` を省くと公式ランチャーの場所(`%APPDATA%\.minecraft\logs\latest.log`)を見ます。CurseForge や Prism などはインスタンスのフォルダを指定してください
- 神経の場所は `--hub`(既定 `ws://127.0.0.1:8765`)。神経を別のマシンやDockerで動かしているならそのアドレスにします
- 起動後に増えた行だけを送ります。神経が落ちていても、つながるまで待って送り直します
- `--dry-run --from-start --once` で、今あるログをどう読んだかを表示だけして終わります(自分のログで確かめる用)
- `--log` には、ゲームが回した過去のログ(`logs\2026-12-18-1.log.gz` など)も渡せます。圧縮されたログは先頭から全部読んで終わります(`--dry-run` と組み合わせて確認に使えます)

読み取るもの:

| kind | 例 | 状態ストア | 頭に渡す |
| --- | --- | --- | --- |
| `session.user` | `Setting user: haoling` | facts.player | |
| `world.starting` / `world.load` / `world.stop` | 内蔵サーバーの起動、ワールド名 | facts.version / world / in_world | |
| `server.connect` | マルチの接続先 | facts.server | |
| `player.joined` / `player.left` | 参加・退出 | facts.in_world | 自分の参加だけ |
| `advancement` | 進捗・目標・挑戦の達成 | progress.advancements | 自分の初めての達成 |
| `death` | 死亡メッセージ | progress.deaths / last_death | 自分の死亡 |
| `chat` / `system` | チャット欄のほかの文 | 最近の出来事のみ | |

チャット欄の文は英語と日本語の形を見分けます。ほかの言語や見分けられない文は `system` として本文だけ渡します。座標・体力・インベントリ・Mekanismの機械の状態はログに出ないので、必要になったら小さな自作Modで同じ `game.log` の形にして足す予定です。

届いた `game.log` はすべて状態ストアのSQLite(`game_events` テーブル)に入り、`/api/game-events` で新しい順に読めます。頭に渡すもの(上の表)は、能動発話のクールダウン(20秒)を通ってから頭が話すかどうかを決めます。

## 返事を声で読み上げる(口)

[VOICEVOX](https://voicevox.hiroshiba.jp/) を起動しておくと、頭の返事をゲームPCのスピーカーで読み上げます。VOICEVOX 互換のエンジン(AivisSpeech、COEIROINK v1 など)でもかまいません。追加で入れるものはありません(Windows は標準の winsound、mac は afplay、Linux は paplay / aplay / ffplay で鳴らします)。

```sh
uv run guide-mouth --list-speakers          # 声の番号を一覧する
uv run guide-mouth --say "テストなのだ"       # 神経につながず、その文だけ読む
uv run guide-mouth --speaker 3              # 神経につないで、返事を読み上げる
```

ランチャーなら、VOICEVOX を起動してから設定の「声」を開くと声の一覧が出ます。選んで「試しに聞く」で確かめ、「保存」します(「声の読み上げ(VOICEVOX)」も使うになります)。

| 変数 | 既定 | 内容 |
| --- | --- | --- |
| `GUIDE_TTS_SPEAKER` | `3`(VOICEVOX のずんだもん) | 声の番号(`--speaker`) |
| `GUIDE_TTS_SPEED` / `GUIDE_TTS_PITCH` / `GUIDE_TTS_INTONATION` / `GUIDE_TTS_VOLUME` | `1.0` / `0.0` / `1.0` / `1.0` | 速さ・高さ・抑揚・大きさ |
| `GUIDE_TTS_URL` | `http://127.0.0.1:50021` | エンジンのアドレス(AivisSpeech は `http://127.0.0.1:10101`) |

- 文ごとに声を作り、1文目を鳴らしているあいだに次の文を作るので、長い返事でも鳴り始めは早めです
- URL・絵文字・Markdown の記号は読みません
- プレイヤーが話し始めたら(`tts.stop`)途中で止めます
- エンジンにつながらないときは読み上げを飛ばし、文字の返事だけになります(会話は止まりません)
- 神経が別のPCにあっても、口はスピーカーのあるPCで動かします(`--hub` と `--token` は目と同じ)

### 別のPC・スマホで鳴らす

VOICEVOX は神経から届く所に1つ置けば足ります。神経が声を作る窓口(`/api/tts`)を持っているので、鳴らす側の端末に VOICEVOX は要りません。神経は `GUIDE_TTS_URL`(既定は同じPCの `http://127.0.0.1:50021`)の VOICEVOX を使います。

- **スマホ・タブレット・別のPCのブラウザ**: `http://<神経のアドレス>:8765/mouth?token=<合言葉>` を開いて「はじめる」を押します。神経の起動ログにこのアドレスが出ます。合言葉はダッシュボードと同じくクッキーに入るので、次からは `/mouth` だけで開けます。返事は字幕のように画面にも出ます。声・速さ・大きさは「声の設定」で端末ごとに変えられます
- **別のPCで `guide-mouth`**: `uv run guide-mouth --engine hub --hub ws://<神経のアドレス>:8765 --token <合言葉>` で、声を神経に作ってもらいます

口が2つ以上つながっているときは、最後につないだものが読み上げます(声が重ならないように)。スマホで開けばスマホが、閉じればまた前の口が読み上げます。

- スマホのブラウザは裏に回ったページの通信を止めることがあります。ページは聞こえないほど小さな音を流し続けて止められにくくし(「声の設定」で切れます)、表に戻ったらすぐつなぎ直します。切れていた間の返事は、1分以内につなぎ直せば読み直します
- 読み上げ中は画面を点けたままにします
- 神経を Docker で動かすなら、VOICEVOX も `voicevox/voicevox_engine` のイメージで隣に置き、`GUIDE_TTS_URL=http://voicevox:50021` にします
- 神経と別のPCの VOICEVOX アプリを使うときは、VOICEVOX の設定で外からの接続を許可します
- 家の外から使うなら、ほかと同じく HTTPS のリバースプロキシの後ろに置きます(スマホのブラウザは、画面を点けたままにする機能を HTTPS か `localhost` でしか使えません)

## 画面を見る(手前のウィンドウ → 撮ってよいか → 観察係)

読み取りの本線は画面です。ゲームごとの検出コードは持たず、何が写っているかは神経の観察係(画像を読めるモデル、頭とは別)が判断します。

```sh
uv run --extra screen guide-eye-screen   # ゲームPC(Windows)で。mss / numpy / pillow も入る
```

流れ:

1. 画面の目は一番手前のウィンドウを見張り、変わったらタイトルとプロセス名だけを神経へ送ります(`window.focus`。画素は読まない)
2. 神経が撮ってよいかを決めて返します(`capture.permit`)。決め方は下の表の順。返事が来るまで、また撮らないと言われたウィンドウは撮りません。モニター全体は撮りません
3. 撮ってよいウィンドウの中身だけを撮り、ウィンドウが変わった直後・前に送った画像から大きく変わったとき(2秒に1回まで)・30秒ごとに `screen.frame` を送ります。載せるのは縮小したウィンドウ全体(幅1280pxまでのJPEG)と、変わったのが一部なら、その切り抜きです
4. 観察係が前回の画像と見比べて「何をしているか」「何が変わったか」「声をかける価値があるか」を書き(`screen.observed`)、神経が状態ストア(ゲームごとの `facts.observed`)と出来事に入れます。声をかける価値があれば、頭が自分から話すかを決めます。ふだん頭は観察の文を読むだけですが、プレイヤーが「見て」と頼んだ画面、頭が `read_screen` で頼んだ画面、観察係が「文だけでは伝わりにくい」(`show_head`)と言った画面は、頭にも画像を添えます
5. プレイヤーに「y16まで掘ったら教えて」のように頼まれると、頭が条件を見張り(`watch` ツール)に登録します。値で判定できるもの(Modやログが読んだ値)は神経が値が届くたびに確かめ、画面でしか分からないもの(「ボスの体力バーが出たら」)は観察係が見るたびに確かめます。満たした瞬間に頭が呼ばれ、必ずプレイヤーに伝えます(`watch.fired`)。見張りは状態ストアに保存され、ダッシュボードの状態欄に出ます

撮ってよいかの決め方(先に当たったものが勝つ):

| 順 | 決め方 |
| --- | --- |
| 1 | `GUIDE_CAPTURE_DENY` に当たれば撮らない |
| 2 | `GUIDE_CAPTURE_ALLOW` に当たれば撮る |
| 3 | 私的なアプリ(パスワード管理、メール、チャット、ターミナル、エディタなど)や、タイトルに「パスワード」「ログイン」「銀行」「受信トレイ」などを含むもの、神経のダッシュボードは撮らない |
| 4 | 前に決めたことを覚えていればそれに従う(SQLite の `capture_policy`。タイトルの数字は同じものとみなす) |
| 5 | `GUIDE_SYSTEM_MODEL` があれば、タイトルとプロセス名を文字だけで聞く(画像は送らない。タイトルのメールアドレスは伏せる) |

システムモデルには、どのゲームに関係するウィンドウかも名付けてもらいます(ランチャー・アップデート画面・本体・攻略サイトは同じ名前)。撮る一覧(`GUIDE_CAPTURE_ALLOW`)に当たったウィンドウも、名前だけは聞きます。観察係の記憶(前の画像・様子・最近の変化)と状態ストアの `facts.observed` はこの名前ごとに分かれるので、いくつかのゲームを行き来しても、ランチャーで立てた計画を本体に持ち越せます。システムモデルが無ければプロセス名で分けます。
| 6 | 決められなければ `GUIDE_CAPTURE_UNKNOWN`(既定は撮らない) |

一覧はプロセス名と完全一致か、タイトルに含まれるかで当てます(大文字小文字は区別しません)。たとえば Minecraft を必ず撮るなら `GUIDE_CAPTURE_ALLOW=javaw.exe`。

観察係の予算は1時間あたりのドル(`GUIDE_OBSERVER_BUDGET`、既定 1.0)で、APIが返す実際の費用(OpenRouter の `usage.cost`)で数えます。費用を返さないAPIでは1回 $0.002 と見積もります。予算が足りないあいだに届いたフレームは1枚だけ待たせ、より大事なもの(ウィンドウが変わった > 変化が大きい > 定期)が来たら入れ替えるので、小さい変化から間引かれます。使った額は `screen.observed` の `budget` に載ります。

観察の頻度は low(ふだん)と high の2つで、low で始まります。low では観察係は前に見てから10秒あけ、頭が自分から呼ばれるのも60秒に1回までです。high は観察係が予算の許すかぎり細かく見て、頭は40秒に1回まで呼ばれます(戦闘中は頭が話さないので、20秒おきに呼んでも黙るだけになるため控えめにしています)。どちらにするかはゲームごとに書かず、頭が `set_observe_mode` ツールで決めます(ボス戦や時間制限のある戦いが始まったら high、終わったら low)。high は戻し忘れても10分(頭が `minutes` で最長30分まで決める)で low に戻ります。ウィンドウが変わった、「見て」と頼まれた、頭の `read_screen`、見張りの知らせは low でも待ちません。切り替えは `pace.changed` に残ります。

観察係が画像から何を読むかは、神経もゲームも動かさずに画像ファイルで試せます:

```sh
uv run --extra screen guide-observe tests/fixtures/minecraft/screens --title "Minecraft* 1.21.1" --process javaw.exe
```

- 排他フルスクリーンだと真っ黒に撮れることがあります。ウィンドウか、ボーダーレス(フルスクリーンをオフにして最大化)で遊んでください
- 撮るのに失敗しても(BitBlt のタイムアウトなど)落ちずに次の回にまた撮ります
- 神経につなぎ直したら、手前のウィンドウを送り直して返事をもらい直します
- `--dry-run` で、送らずに出すはずの封筒を表示します(画像は省く)。撮ってよいかは神経の代わりにその場の決まり(1〜3と6)で決めます
- `--save <フォルダ>` で、送ったフレームをPNG(とJSON)で保存します

目の設定:

| 変数 | 既定 | 内容 |
| --- | --- | --- |
| `GUIDE_SCREEN_FPS` | `2` | 1秒に何回見張って撮るか |
| `GUIDE_SCREEN_MIN_INTERVAL` | `2` | 変化で送る間隔の下限(秒) |
| `GUIDE_SCREEN_KEYFRAME` | `30` | 変化が無くても送る間隔(秒) |
| `GUIDE_SCREEN_CHANGE` | `0.03` | 「変わった」とみなす差(0〜1) |
| `GUIDE_SCREEN_RING` | `12` | 手元に残すフレームの数 |
| `GUIDE_SCREEN_SAVE` | 未設定 | 送ったフレームを保存するフォルダ |

神経の設定:

| 変数 | 既定 | 内容 |
| --- | --- | --- |
| `GUIDE_OBSERVER_MODEL` | 未設定 | 観察係のモデル(画像を読めるもの)。未設定なら観察係はおらず、届いたフレームは見ずに捨てる。接続先とキーは頭と同じ |
| `GUIDE_OBSERVER_BUDGET` | `1.0` | 観察係の予算(1時間あたりのドル) |
| `GUIDE_SYSTEM_MODEL` | 未設定 | 撮ってよいか迷ったときに文字だけで聞くモデル(出力の補正と同じもの) |
| `GUIDE_CAPTURE_ALLOW` | 未設定 | 撮るウィンドウ(プロセス名かタイトルの一部、カンマ区切り) |
| `GUIDE_CAPTURE_DENY` | 未設定 | 撮らないウィンドウ(同上) |
| `GUIDE_CAPTURE_UNKNOWN` | `deny` | 決められなかったウィンドウを撮るか(`allow` で撮る) |
| `GUIDE_OBSERVER_HINTS` | `1` | 観察係にModやログの値を見せるか(`0` で見せない。観察係だけの精度を測るとき) |
| `GUIDE_PACE` | `on` | 観察の頻度を切り替えるか(`off` でいつも high と同じ速さ。頭に `set_observe_mode` も出さない) |
| `GUIDE_PACE_LOW_GAP` / `GUIDE_PACE_HIGH_GAP` | `10` / `0` | 観察係が前に見てから次に見るまであける秒数 |
| `GUIDE_PACE_LOW_COOLDOWN` / `GUIDE_PACE_HIGH_COOLDOWN` | `60` / `40` | 頭が自分から呼ばれる間隔の下限(秒) |
| `GUIDE_PACE_HIGH_MINUTES` | `10` | high が自動で low に戻るまでの既定の分(最長30) |
| `GUIDE_GATHER_SEC` | `3` | ゲームのイベントが来てから何秒待ち、同じ頃のイベントとまとめて頭を呼ぶか(`0` ですぐ呼ぶ) |

## 攻略の相談役(作戦係・調査係)

「このボスどう倒したらいい?」と聞くと、頭が相談役(`guide-consult`)に頼み、1〜2分後に出典付きの答えを必ず伝えます。作戦係(賢いモデル)が何を調べるかを決め、調査係(安いモデル+OpenRouter の検索ツール)が攻略サイトを調べて `knowledge/<ゲーム名>/<話題>.md` にメモを残します。同じ話題は30日はメモから答え、検索しません。検索も頭と同じ OpenRouter のキーで行います(exa なら1回 $0.007)。

```powershell
uv run guide-consult                                       # 神経につなぐ(ランチャーでは GUIDE_HEAD=openai のとき既定で起動)
uv run guide-consult --ask "〇〇の倒し方" --game "エンドフィールド"   # 神経につながず1回だけ答える
```

| 変数 | 既定 | 内容 |
| --- | --- | --- |
| `GUIDE_STRATEGY_MODEL` | 頭のモデル | 作戦係のモデル |
| `GUIDE_STRATEGY_REASONING` | `low` | 作戦係の考える量 |
| `GUIDE_RESEARCH_MODEL` | 観察係のモデル | 調査係のモデル |
| `GUIDE_RESEARCH_ENGINE` | `exa` | OpenRouter の検索エンジン(`parallel` / `perplexity` / `native` など) |
| `GUIDE_CONSULT_BUDGET` | `0.20` | 相談1回の上限(ドル)。超えたらそれ以上調べない |
| `GUIDE_KNOWLEDGE_DIR` | `knowledge` | 知識メモの置き場所(人が開いて直してもよい) |

## 手の試作(本人のChromeのゲームを撮る・押す)

ブラウザやゲームを操作する「手」の試作です。いつもの Chrome に [Playwright Extension](https://chromewebstore.google.com/detail/playwright-extension/mmlmfjhmonkocbjadbfplnigmagldckm)(Microsoft)を入れておくと、`guide-hand` がその拡張を通してつなぎ、渡したタブのゲーム画面(いちばん大きい `canvas`)を見つけます。DMM のブラウザゲームのように、ゲームが別ドメインの iframe の中にあっても届きます。まだ神経にはつながりません。

```sh
uv sync --extra hand
uv run guide-hand probe                       # ゲーム画面の場所・大きさ・描画エンジン
uv run guide-hand shot --out game.jpg         # ゲーム画面だけを撮る
uv run guide-hand click 0.5 0.5 --out a.jpg   # 真ん中を押して、1秒後の画面を保存
uv run guide-hand watch --every 2 --count 15  # 描画が続いているか(タブを裏にして試す)
uv run guide-hand record --out routine        # 本人が押すたびに、場所と前後の画面を残す
uv run guide-hand run "ログインボーナスを受け取る" --dry-run              # AIが指示して本人が押す
uv run guide-hand run "ログインボーナスを受け取る" --examples routine     # AIが押して進める
```

- 起動すると Chrome に接続画面が出るので、ゲームのタブを選んで許可します。拡張のトークン(拡張のアイコン → Manage clients)を `GUIDE_HAND_EXTENSION_TOKEN` に入れると許可を省けますが、そのときは新しい空のタブから始まるので `--open <URL>` と組み合わせます。トークンは `.env` に置き、リポジトリには入れないでください
- 座標はゲーム画面の大きさに対する割合(0〜1)です。押すときは Chrome に直接入力を入れるので、本物のマウスカーソルは動きません
- `--background` で、タブを手前に出さずにつなぎます。タブを切り替えても、ウィンドウを後ろに回しても撮れますが、ウィンドウを最小化すると Chrome が描画を止めるので撮れません
- 表示や記録には URL の `?` 以降を出しません(DMM の iframe には認証の値が入っているため)
- `record` は `routine/steps.jsonl`(1行1手: 押した場所と前後の画像のファイル名)と `meta.json` を書きます。Enter で終わります
- `run` は操作係(AI)が目的を果たすまで、画面を見て計画し、押して、確かめるをくり返します。決まった台本はありません。`--examples` に `record` のフォルダを渡すと、いまの画面に似た場面で本人が押した場所を見本として見せます。係は3つです
  - **頭**(`GUIDE_HAND_PLANNER_MODEL`、賢いモデル。空なら GUIDE の頭と同じ `GUIDE_HEAD_MODEL` を使います): マス目(横 A〜、縦 1〜)を重ねた画面を見て、画面が切り替わらない範囲の計画を立てます。1手ずつ「何を押すか(言葉とマス)」と「押すとどうなるはずか」を書きます。押す物が複数あれば1つずつ数え上げ、スクロールはドラッグの手で書きます。座標は書かないので、モデルごとの座標の流儀に左右されません。呼ばれるのは最初・計画を終えたとき・手が予定外を見つけたときだけです
  - **手**(`GUIDE_HAND_MODEL`、安くて速いモデル。空なら `GUIDE_OBSERVER_MODEL`): 計画の手を順に押し、押す前と後の画面を見比べて期待どおりかを確かめます。外れたとき・画面が変わらなかったとき・取り消せない確認が出たときは、続けずに頭へ返します(取り消せないものは止まります)
  - **座標係**(`GUIDE_HAND_GROUNDER_MODEL`、任意): 押す物の言葉から正確な座標を書きます。場所の特定に強くしたモデル(推奨 `bytedance/ui-tars-1.5-7b`、ほかに Qwen3-VL / Qwen2.5-VL)は流儀をモデル名から自動で選びます。表に無いモデルは `GUIDE_HAND_GROUNDER_COORDS`(`pixel` / `ratio` / `thousand`)で選びます。頭のマスから離れた場所を答えたら、赤い丸を描いた画面を手に見せて、合っていれば押します。置かなければマスの真ん中を押します
  - 接続先とキーは頭と同じです
  - **分からないときは本人に聞きます**(調査フェーズ): 初めての画面でやり方が分からない、入口が見当たらない、同じところで2回つまずいた、のどれかなら頭は推測で押さずに聞きます。「掘り出し物の入口はどれ」ならゲームの画面で押して見せます(その操作はそのまま進みます。押した物は手が言葉にします)。「一括購入はどう使うのか」のような質問にはターミナルに文で答えます。教わったことは `hand-notes/<ゲームのホスト名>.md`(`--notes` で変更)に書き足され、頭は毎回このメモを読んでから計画します。メモは手で書き足しても構いません
  - `--dry-run` では AI は押さず、「M8 の掘り出し物を押す … 期待: 掘り出し物の画面になる」と指示します。本人が押すと次の手に進み、本人が押した場所と AI の狙いのずれ(画素)も記録します
  - 止まるのは、目的を果たした / 続けられない / 有償の石・課金・ガチャなど取り消せない画面(押さずに止まる) / 頭が「進んでいない」と判断した計画が3回続いた / 計画20回・`--max-steps`(既定60手)・`--max-cost`(既定 $0.30)に達した とき。Ctrl+C か Enter でいつでも止まります
  - 計画と1手ごとの画面・判断・実費・かかった時間を `runs/<日時>/steps.jsonl` と画像に残します(モデル選びの材料)
- 多くのオンラインゲームは規約で自動操作を禁じています。試すゲームの規約は自分で確かめてください

## ダッシュボード

神経の `/dashboard` を開くと、イベントの流れと各コンポーネントの接続状態をその場で見られます。「会話」欄に文字を打つと、PTT押下 → PTT離す → 文字起こし確定 の3つのイベントとして神経に流れ、頭が返事をします。声なしで会話のループを回すための入口です(source は `keyboard@dashboard`)。「ターン状態」には、セッションごとの5つの状態(待機・録音・確定待ち・思考・発話)と直前の遷移、結果キューの数、呼び出し中の頭、状態ストアの中身が出ます。その下の「ゲームの出来事」には、届いた `game.log` が新しい順に並びます(★ は頭に渡したもの)。口(スマホ)がつながっていないときは、返事を文字だけで返したことにしてすぐ待機に戻ります。

`GUIDE_DEBUG=1` で起動したときは、PTT押下や再生完了などのイベントを画面から発行できます。ダッシュボード自体が「デバッガ」というコンポーネントとしてハブにつながり、発行したイベントの source は `debugger@dashboard` になり、既定ではデバッグ用セッション(`debug`)に送られるので、プレイ中のセッションの状態は壊しません。

「モデルと実費」の表には、頭・観察係・システムモデルが呼んだモデルごとに、回数(失敗も含む)・直近1時間と起動からの実費・平均の待ち時間が出ます。実費はAPIが返す `usage.cost`(OpenRouter)で、返さないAPIでは「不明」として数えます。行にカーソルを置くとトークン数が出ます。

## Minecraft の読み取りMod

`mods/minecraft-neoforge` は、Minecraft(NeoForge)のクライアント専用Modです。死亡・進捗・チャット・開いている画面・プレイヤーの状態を、ログと同じ `game.log` の形でハブへ送ります(感覚器)。評価のときは、同じ内容を画面読み取りの正解としてJSONLに残せます。正解の記録は `guide.truth.Truth` で読み、フレームの時刻から「そのとき画面に何が出ていたか」を引けます。詳しくは [mods/minecraft-neoforge/README.md](mods/minecraft-neoforge/README.md) を見てください。

### 目(観察係)とModを束ねる

Modやログと画面の目は対等な感覚器です。どちらかを捨てたり優先したりはせず、ゲームごとに束ねて、どう受け取るかは頭が決めます。

- Modやログが読んだ値は、状態ストアの `facts.sensed[ゲーム名]` に入ります。ゲーム名は規則が名乗る名前(`Minecraft`)で、撮影可否のシステムモデルにも「これまでに出てきたゲーム」として見せるので、観察係の記憶(`facts.observed`)と同じ名前になります。頭のプロンプトでは、同じゲームの見出しの下に「観察係が見た様子」と「Modやログが読んだ値」が並びます(名前は大文字小文字・空白・記号を無視し、片方がもう片方を含めば同じとみなします)
- 観察係が画像を1枚見るたびに、そのゲームのModの最新の値と、最近2分のModやログの出来事(5件まで)を添えます。観察係は数値を画面から読み直さず、Modに分からないことを見ます。Modがすでに伝えた死亡や進捗は notable にしません。添えた内容は `screen.observed` の `hints` に残ります
- 待機中にゲームのイベント(Modの死亡、観察係の notable など)が来たら、`GUIDE_GATHER_SEC` 秒待って同じ頃に来た分をまとめ、頭を1回だけ呼びます。待っているあいだに話しかけられたら、その返事の呼び出しに載せます。待ち時間が過ぎた合図は `turn.gather` イベントとして記録に残ります

## 開発

```sh
uv sync
uv run pytest          # テスト
uv run ruff check .    # lint
uv run pyright         # 型チェック
```

### 構成

| パス | 中身 |
| --- | --- |
| `src/guide/protocol` | イベント共通エンベロープと19種のイベント型 |
| `src/guide/turn` | ターン制御。I/Oを持たない純粋な状態機械 |
| `src/guide/hub` | WSで封筒を受け、記録して、typeで振り分けるハブ |
| `src/guide/session` | セッション。受信箱で封筒を順に受け、状態機械を進め、出た命令を実行する |
| `src/guide/head` | 頭の呼び出し(Fake / OpenAI互換)、プロンプトの4層組み立て(`prompts/`)、出力の検証と修復 |
| `src/guide/state.py` | 状態ストア(ゴール・facts・進捗・recent・最近のゲームの出来事) |
| `src/guide/statedb.py` | 状態ストアの保存先(SQLite) |
| `src/guide/games` | ゲームごとの知識(ログの読み方と、状態ストアへの当て方) |
| `src/guide/mouth` | 口。VOICEVOX 互換のエンジンで返事を声にして鳴らすプラグイン(`guide-mouth`) |
| `src/guide/eye` | 目。Minecraft のログを追いかけて送るもの(`guide-eye-minecraft`)と、手前のウィンドウを見張って撮る画面の目(`screen/`、`guide-eye-screen`) |
| `src/guide/observe` | 撮ってよいかの判定、観察係(VLM)とその予算、画像ファイルで試す `guide-observe` |
| `src/guide/truth.py` | Modが書いた正解の記録を読み、フレームの時刻で状態・画面・出来事を引く |
| `mods/minecraft-neoforge` | Minecraft のクライアント専用Mod(Java、Gradle) |
| `src/guide/replay.py` | 記録したJSONLを偽物の頭で流し直す(録画と再生) |
| `src/guide/launch.py` | 神経・目・プラグインをまとめて起動するランチャー(`guide-launch`、Windows では `guide.cmd`) |
| `src/guide/launch_ui.py` / `src/guide/static/launch.html` | ランチャーの設定と起動・停止の画面 |
| `src/guide/cachecheck.py` | 記録したJSONLから、頭のプロンプトキャッシュの効き具合を出す(`uv run python -m guide.cachecheck 記録.jsonl`) |

### テストの方針

- ターン制御は状態遷移ごとの単体テストと、hypothesisによる約束のテスト(頭の呼び出しは同時に1本まで、結果を失わない、など)で守る
- ハブが記録したJSONLは、そのまま再生テストの素材にする。バグを直すときは、先に再現するログをテストとして足す

## ライセンス

[MIT](LICENSE)
