# GUIDE — Game UI Insight & Dialog Experience

ゲームをプレイしている人のそばで、画面とゲームのログから状況をつかみ、声で話しかけるAIコンパニオン。

- 目(ゲームPC):画面キャプチャ、差分、画面分類、ログ監視
- 神経(自宅サーバ):イベントハブ、状態ストア、ターン制御、プロンプト組み立て
- 頭(クラウドLLM):会話とキャラクター
- 口(スマホ):VRMアバター、音声再生

設計メモ: 別途 Claude Doc で管理しています。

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
| `GUIDE_RECORD_DIR` | 未設定(Dockerでは `/data/recordings`) | 指定するとイベントをJSONLに記録する |
| `GUIDE_DB` | `guide.db`(Dockerでは `/data/guide.db`) | 状態ストアのSQLiteファイル。神経を再起動しても続きから始まる |
| `GUIDE_ENV_FILE` | `.env` | 起動時に読む `.env` の場所 |
| `GUIDE_DEBUG` | 未設定 | `1` でダッシュボードからのイベント発行を有効にする(開発用) |
| `GUIDE_HEAD` | `fake` | 頭の実装。`fake`(決まった返事をする偽物)か `openai`(OpenAI互換API) |
| `GUIDE_HEAD_BASE_URL` | `https://openrouter.ai/api/v1` | OpenAI互換APIの接続先 |
| `GUIDE_HEAD_API_KEY` | 未設定 | APIキー |
| `GUIDE_HEAD_MODEL` | 未設定 | 頭のモデル(`openai` のとき必須。例 `google/gemini-2.5-flash`) |
| `GUIDE_HEAD_STRUCTURED` | `1` | `1` で構造化出力(JSONスキーマ指定)を使う。対応していないモデルは `0` |
| `GUIDE_SYSTEM_MODEL` | 未設定 | 指定すると、頭の出力が壊れていたときに同じ接続先のこのモデルで直す |
| `GUIDE_GAME_PROFILE_FILE` / `GUIDE_CHARACTER_FILE` / `GUIDE_ADVANCED_FILE` | 未設定 | プロンプトの層2〜4の文面を書いたファイル |

OpenRouterで試す例:

```sh
GUIDE_DEBUG=1 GUIDE_HEAD=openai GUIDE_HEAD_API_KEY=sk-or-... GUIDE_HEAD_MODEL=google/gemini-2.5-flash uv run guide-nerve
```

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

## 画面を見る(Minecraft の死亡と進捗)

読み取りの本線は画面です。ゲームPCで画面の目を動かすと、画面を撮り続け、変化のあったフレームだけ画面分類にかけ、場面に入った瞬間に `screen.classified` を神経へ送ります。ログもModも要りません。

```sh
uv run --extra screen guide-eye-screen   # 画面の目に要る mss / numpy / pillow も入る
```

今見分けるのは2つです。どちらも文字は読まず、色と配置だけで決めるので、ゲームの言語やGUIの大きさ、Modに左右されにくくしています。何が書いてあるかは、見つけた場所の切り抜き(JPEG、幅640pxまで)を封筒に載せて頭(VLM)に見せ、頭が読んで話すかどうかを決めます。

| scene | 見るところ | 頭に見せる切り抜き | 状態ストア |
| --- | --- | --- | --- |
| `minecraft.death` | 画面全体に重なる赤い幕の色域、下半分の赤み、真ん中のボタンの灰色、上の白い題字(Minecraft 1.21.1 の値) | 題字・死因・点数のあたり | progress.deaths |
| `minecraft.toast` | 右端に貼りついた、一色で塗られた横長の箱と、その中の文字や絵。進捗・レシピ・Modの通知など種類は問わない | トーストの箱 | progress.toasts_seen |

- 2フレーム続けて見えたら「入った」、3フレーム続けて消えたら「出た」とみなし、入った瞬間に1回だけ送ります
- 頭のモデルは画像を読めるもの(VLM)にしてください
- ログの目と両方動かしても、15秒以内に両方から届いた死亡は1回として数え、頭にも1回だけ渡します
- Windows では、Minecraft のウィンドウの中身だけを、Minecraft が一番手前にあるときだけ撮ります(タイトルに `Minecraft` を含み、クラス名が `GLFW30` のウィンドウ)。ブラウザやターミナルが手前にあるあいだは何も見ません。別のタイトルなら `--window <タイトルの一部>`
- 排他フルスクリーンだと真っ黒に撮れることがあります。ウィンドウか、ボーダーレス(ビデオ設定のフルスクリーンをオフにして最大化)で遊んでください
- 撮るのに失敗しても(BitBlt のタイムアウトなど)落ちずに次の回にまた撮ります
- `--window ""` にすると画面全体を撮ります。複数モニターなら `--monitor`(1 が主モニター)、画面の一部だけなら `--region x,y,幅,高さ`。撮る速さは `--fps`(既定 4)
- `--dry-run` で、送らずに出すはずのイベントを表示します
- `--save <フォルダ>` で、場面に入ったフレームをPNG(と判定の手がかりのJSON)で保存します。画面カタログの例画像集めに使います
- `--replay <フォルダか画像>` で、画像を1枚ずつ分類して判定と手がかりを表示します。Minecraft で F2 を押して撮ったスクリーンショット(インスタンスの `screenshots` フォルダ)で、正しく見えるかを確かめられます

| 変数 | 既定 | 内容 |
| --- | --- | --- |
| `GUIDE_GAME` | `minecraft` | どのゲームの検出器を使うか |
| `GUIDE_SCREEN_WINDOW` | `Minecraft` | 撮るウィンドウのタイトルの一部(Windows)。空にすると画面全体 |
| `GUIDE_SCREEN_MONITOR` | `1` | ウィンドウを撮らないときに撮るモニター |
| `GUIDE_SCREEN_REGION` | 未設定 | 撮る範囲 `x,y,幅,高さ` |
| `GUIDE_SCREEN_FPS` | `4` | 1秒に撮る枚数 |
| `GUIDE_SCREEN_RING` | `12` | 手元に残すフレームの数(フルHDで1枚約6MB) |
| `GUIDE_SCREEN_SAVE` | 未設定 | 場面に入ったフレームを保存するフォルダ |

## ダッシュボード

神経の `/dashboard` を開くと、イベントの流れと各コンポーネントの接続状態をその場で見られます。「会話」欄に文字を打つと、PTT押下 → PTT離す → 文字起こし確定 の3つのイベントとして神経に流れ、頭が返事をします。声なしで会話のループを回すための入口です(source は `keyboard@dashboard`)。「ターン状態」には、セッションごとの5つの状態(待機・録音・確定待ち・思考・発話)と直前の遷移、結果キューの数、呼び出し中の頭、状態ストアの中身が出ます。その下の「ゲームの出来事」には、届いた `game.log` が新しい順に並びます(★ は頭に渡したもの)。口(スマホ)がつながっていないときは、返事を文字だけで返したことにしてすぐ待機に戻ります。

`GUIDE_DEBUG=1` で起動したときは、PTT押下や再生完了などのイベントを画面から発行できます。ダッシュボード自体が「デバッガ」というコンポーネントとしてハブにつながり、発行したイベントの source は `debugger@dashboard` になり、既定ではデバッグ用セッション(`debug`)に送られるので、プレイ中のセッションの状態は壊しません。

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
| `src/guide/eye` | 目。Minecraft のログを追いかけて送るもの(`guide-eye-minecraft`)と、画面の目(`screen/`、`guide-eye-screen`) |
| `src/guide/replay.py` | 記録したJSONLを偽物の頭で流し直す(録画と再生) |

### テストの方針

- ターン制御は状態遷移ごとの単体テストと、hypothesisによる約束のテスト(頭の呼び出しは同時に1本まで、結果を失わない、など)で守る
- ハブが記録したJSONLは、そのまま再生テストの素材にする。バグを直すときは、先に再現するログをテストとして足す

## ライセンス

[MIT](LICENSE)
