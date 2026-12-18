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

## ダッシュボード

神経の `/dashboard` を開くと、イベントの流れと各コンポーネントの接続状態をその場で見られます。「会話」欄に文字を打つと、PTT押下 → PTT離す → 文字起こし確定 の3つのイベントとして神経に流れ、頭が返事をします。声なしで会話のループを回すための入口です(source は `keyboard@dashboard`)。「ターン状態」には、セッションごとの5つの状態(待機・録音・確定待ち・思考・発話)と直前の遷移、結果キューの数、呼び出し中の頭、状態ストアの中身が出ます。口(スマホ)がつながっていないときは、返事を文字だけで返したことにしてすぐ待機に戻ります。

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
| `src/guide/state.py` | 状態ストア(ゴール・facts・進捗・recent) |
| `src/guide/replay.py` | 記録したJSONLを偽物の頭で流し直す(録画と再生) |

### テストの方針

- ターン制御は状態遷移ごとの単体テストと、hypothesisによる約束のテスト(頭の呼び出しは同時に1本まで、結果を失わない、など)で守る
- ハブが記録したJSONLは、そのまま再生テストの素材にする。バグを直すときは、先に再現するログをテストとして足す

## ライセンス

[MIT](LICENSE)
