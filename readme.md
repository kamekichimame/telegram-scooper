特定のチャット(`CHAT_ID`)に届いたメディアを自動でダウンロードして保存するサーバー。

初回起動(認証コード取得)
```bash
docker compose run --rm telegram-auto-save-media python3 downloader/main.py
```

## 動作

- 監視チャットへのメディア投稿・Telegram URL を Telethon のイベントで検知して即時ダウンロードし、成功したメッセージは削除する。
- `SCAN_INTERVAL_DURATION` ごとに直近 `SCAN_RANGE_DURATION` 分の履歴を再スキャンし、イベントの取りこぼしと失敗分を回収する。
- 失敗したメディアは `RETRY_INTERVAL_DURATION` 間隔で再試行し、最初に検知してから `RETRY_GIVEUP_DURATION` を過ぎても成功しないものは「失敗」確定として以後再試行しない。
- 失敗の通知は「初回の失敗」と「打ち切り確定」の2回だけ。途中のリトライ失敗はログのみ。
- ファイル名の先頭に監視チャットの message_id をゼロ埋めして付与するため、名前順ソート = 監視チャットへ届いた順になる。
  例) `000002525-saved_2525_IMG_2387.HEIC`
- 処理状態は SQLite (`./state/state.db`) に保存する。**このボリュームを消すと、チャットに残っている直近分が再ダウンロードされる。**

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
| `FILENAME_ID_PAD` | `9` | ファイル名の message_id ゼロ埋め桁数（`0` で無効） |
| `DATA_DIR` | `/app` (ローカルはリポジトリ直下) | データディレクトリの基準パス |
| `DOWNLOAD_DIR` | `<DATA_DIR>/downloads` | ダウンロード先 |
| `SESSION_PATH_DIR` | `<DATA_DIR>/session` | Telethon セッションの保存先 |
| `STATE_PATH_DIR` | `<DATA_DIR>/state` | 状態DBの保存先 |

期間の設定はすべて分単位。`SCAN_RANGE_DURATION` は `RETRY_GIVEUP_DURATION` より大きくすること（打ち切り前にスキャン範囲から外れてしまうため）。

`/app` が存在しない環境（Docker 外）では、データディレクトリと `.env` の既定値がリポジトリ直下になるため、そのままローカル実行できる。

```bash
python3 downloader/main.py
```

`.env` の場所だけは `.env` 自身では指定できないので、別の場所に置く場合は環境変数 `DOTENV_PATH` を使う。

```bash
DOTENV_PATH=/etc/tg/.env DATA_DIR=/var/lib/tg python3 downloader/main.py
```

## 状態DBの確認

```bash
sqlite3 state/state.db "select message_id, status, attempts, last_error from messages order by message_id desc limit 20"
```
