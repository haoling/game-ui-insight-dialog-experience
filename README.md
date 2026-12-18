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

設定は環境変数で渡します。

| 変数 | 既定 | 内容 |
| --- | --- | --- |
| `GUIDE_HOST` | `127.0.0.1`(Dockerでは `0.0.0.0`) | 待ち受けるアドレス |
| `GUIDE_PORT` | `8765` | 待ち受けるポート |
| `GUIDE_RECORD_DIR` | 未設定(Dockerでは `/data/recordings`) | 指定するとイベントをJSONLに記録する |
| `GUIDE_DEBUG` | 未設定 | `1` でダッシュボードからのイベント発行を有効にする(開発用) |

## ダッシュボード

神経の `/dashboard` を開くと、イベントの流れと各コンポーネントの接続状態をその場で見られます。`GUIDE_DEBUG=1` で起動したときは、PTT押下や再生完了などのイベントを画面から発行できます。発行したイベントの source は `debug@dashboard` になり、既定ではデバッグ用セッション(`debug`)に送られるので、プレイ中のセッションの状態は壊しません。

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

### テストの方針

- ターン制御は状態遷移ごとの単体テストと、hypothesisによる約束のテスト(頭の呼び出しは同時に1本まで、結果を失わない、など)で守る
- ハブが記録したJSONLは、そのまま再生テストの素材にする。バグを直すときは、先に再現するログをテストとして足す

## ライセンス

[MIT](LICENSE)
