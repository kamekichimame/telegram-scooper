# telegram-scooper

特定のチャット(`CHAT_ID`)に届いたメディアを自動でダウンロードして保存するサーバー。
rclone（`rclone crypt` 暗号化対応）によるクラウドストレージ保存、Telethon リジューム・再試行、Telegram 風 WebUI を内蔵しています。

## Docker Compose での実行例

`.env.template` を参考に `.env` を作成し、以下のような `compose.yaml` を用意します。

```yaml
services:
  telegram-scooper:
    image: ghcr.io/kamekichimame/telegram-scooper:latest
    container_name: telegram-scooper
    restart: unless-stopped
    ports:
      - "8080:8080"
    volumes:
      - ./.env:/app/.env
      - ./downloads:/app/downloads
      - ./staging:/app/staging
      - ./rclone:/app/rclone
      - ./session:/app/session
      - ./state:/app/state
    logging:
      driver: json-file
      options:
        max-size: "10m"
        max-file: "3"

networks:
  default:
    enable_ipv6: true
```

初回起動（認証コード取得）:
```bash
docker compose run --rm telegram-scooper
```

認証完了後、バックグラウンドで起動:
```bash
docker compose up -d
```

## 動作

- 監視チャットへのメディア投稿・Telegram URL を Telethon のイベントで検知して即時ダウンロードし、保存完了したメッセージは削除する。
- ドキュメント類は `.part` ファイルを保持し、中断時はチャンク境界からリジュームする（`FileReferenceExpiredError` 時の再取得、`FloodWaitError` 待機、指数バックオフ対応）。
- `RCLONE_REMOTE` を設定すると、ローカル一時領域（`STAGING_DIR`）にダウンロード完了後、`rclone moveto` でクラウド（`rclone crypt` リモート含む）へ転送し、転送成功後にローカルファイルを削除する。転送完了までは元メッセージを削除しない。
- `SCAN_INTERVAL_DURATION` ごとに直近 `SCAN_RANGE_DURATION` 分の履歴を再スキャンし、イベントの取りこぼしと失敗分を回収する。
- `REMOTE_SYNC_INTERVAL_DURATION` ごとにリモート/ローカルの実ファイル一覧（`rclone lsf` 等）と DB を突合し、外部から削除されたファイルの DB エントリ（およびメディアが 0 件になった親メッセージ）を自動整理する。
- 失敗したメディアは `RETRY_INTERVAL_DURATION` 間隔で再試行し、最初に検知してから `RETRY_GIVEUP_DURATION` を過ぎても成功しないものは「失敗」確定として以後再試行しない。
- 失敗の通知は「初回の失敗」と「打ち切り確定」の2回だけ。途中のリトライ失敗はログのみ。
- ファイル名の先頭に監視チャットの message_id をゼロ埋めして付与するため、名前順ソート = 監視チャットへ届いた順になる。
  例) `000002525-saved_2525_IMG_2387.HEIC`
- 処理状態は SQLite (`./state/state.db`) に保存する。**このボリュームを消すと、チャットに残っている直近分が再ダウンロードされる。**

## Telegram 風 WebUI

- `WEBUI_ENABLED=true`（既定）で `http://localhost:8080` に WebUI が起動します。
- 認証機能は内蔵していません。外部公開する場合は Authelia 等のリバースプロキシ配下で運用してください。
- 主な機能:
  - メッセージと保存ファイル（および URL 経由の元メッセージキャプション・転送元・`t.me` リンク）の対応を Telegram チャット風に一覧表示
  - ファイル名・本文・送信元・ステータス・ストレージ種別での検索/フィルタ
  - 画像ライトボックス・動画/音声のインライン再生（`rclone crypt` 保存分も内部 `rclone serve http` 経由で自動復号・シーク再生に対応）
  - 進行中ダウンロード/アップロードのリアルタイム進捗表示（SSE）
  - 失敗メッセージの手動リトライ、手動スキャン、リモート同期（安全装置超過時の強制同期含む）、ファイル＋DB同時削除

## rclone / rclone crypt の設定

1. `./rclone/rclone.conf` を配置し、任意のクラウドバックエンドと（必要なら）それをラップする `crypt` リモートを定義します。
2. `.env` に `RCLONE_REMOTE=gdrive-crypt:telegram-media` のように指定します。
   - `rclone.conf` の代わりに rclone 標準の `RCLONE_CONFIG_*` 環境変数も利用可能です。
   - `RCLONE_REMOTE` が空の場合は従来通り `DOWNLOAD_DIR` へローカル保存します。

## 環境変数

| 変数 | 既定値 | 説明 |
|---|---|---|
| `API_ID` / `API_HASH` / `PHONE` | - | Telegram API 認証情報 |
| `CHAT_ID` | `me` | 監視対象チャット |
| `USE_IPV6` | `false` | IPv6 で接続する |
| `SCAN_INTERVAL_DURATION` | `10` | 定期スキャンの間隔（分） |
| `SCAN_RANGE_DURATION` | `7200` | スキャン対象とする直近期間（分 = 5日） |
| `RETRY_INTERVAL_DURATION` | `10` | 失敗メッセージの再試行間隔（分） |
| `RETRY_GIVEUP_DURATION` | `2880` | 打ち切りまでの期間（分 = 2日） |
| `STATE_RETENTION_DURATION` | `0` | 状態DBの保持期間（分、`0` = 無期限） |
| `DOWNLOAD_CONCURRENCY` | `3` | 同時ダウンロード数 |
| `DOWNLOAD_MAX_RETRIES` | `3` | 1回の処理内での短期リトライ回数 |
| `DOWNLOAD_RETRY_BASE_DELAY` | `5` | 短期リトライの基本待機秒数（指数バックオフ） |
| `FILENAME_ID_PAD` | `9` | ファイル名の message_id ゼロ埋め桁数（`0` で無効） |
| `MESSAGE_PREFIX` | `System` | 通知メッセージ先頭のプレフィックス（空で無効） |
| `RCLONE_REMOTE` | `""` | 保存先 rclone リモート（例: `gdrive-crypt:tg`、空でローカル保存） |
| `RCLONE_CONFIG` | `<DATA_DIR>/rclone/rclone.conf` | `rclone.conf` のパス |
| `RCLONE_TRANSFERS` | `2` | rclone 同時転送数 |
| `RCLONE_EXTRA_ARGS` | `""` | rclone へ渡す追加オプション |
| `RCLONE_SERVE_PORT` | `8081` | 内部 `rclone serve http` ポート |
| `REMOTE_SYNC_INTERVAL_DURATION` | `60` | 外部削除ファイルの DB 同期スキャン間隔（分、`0` で無効） |
| `REMOTE_SYNC_GRACE_DURATION` | `5` | 保存直後の猶予時間（分） |
| `REMOTE_SYNC_SAFETY_THRESHOLD` | `0.5` | 自動削除を安全停止する欠損率の閾値（5件以上時） |
| `WEBUI_ENABLED` | `true` | WebUI を有効化 |
| `WEBUI_HOST` / `WEBUI_PORT` | `0.0.0.0` / `8080` | WebUI の待受アドレス・ポート |
| `WEBUI_ONLY` | `false` | Telegram へ接続せず WebUI のみ起動する |
| `DATA_DIR` | `/app` (ローカルはリポジトリ直下) | データディレクトリの基準パス |
| `DOWNLOAD_DIR` | `<DATA_DIR>/downloads` | ローカル保存先 |
| `STAGING_DIR` | `<DATA_DIR>/staging` | rclone 転送前の一時保存先 |
| `SESSION_PATH_DIR` | `<DATA_DIR>/session` | Telethon セッションの保存先 |
| `STATE_PATH_DIR` | `<DATA_DIR>/state` | 状態DBの保存先 |

期間の設定はすべて分単位。`SCAN_RANGE_DURATION` は `RETRY_GIVEUP_DURATION` より大きくすること（打ち切り前にスキャン範囲から外れてしまうため）。

## 状態DBの確認

```bash
sqlite3 state/state.db "select message_id, status, attempts, last_error from messages order by message_id desc limit 20"
```
