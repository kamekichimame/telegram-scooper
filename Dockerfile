FROM rclone/rclone:latest AS rclone_bin

FROM python:3.14-slim

ENV PYTHONUNBUFFERED=1

# rclone バイナリを内蔵 (crypt を含む全バックエンド対応)
COPY --from=rclone_bin /usr/local/bin/rclone /usr/local/bin/rclone

# 作業ディレクトリを設定
WORKDIR /app

# 依存関係をインストール
COPY ./requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ソースコードと WebUI 静的ファイルをコピー
COPY ./downloader ./downloader
COPY ./webui ./webui

EXPOSE 8080

# コンテナ起動時にスクリプトを実行
CMD ["python", "downloader/main.py"]
