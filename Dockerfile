FROM python:3.14-slim

ENV PYTHONUNBUFFERED=1

# 作業ディレクトリを設定
WORKDIR /app

# 依存関係をインストール
COPY ./requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ソースコードをコピー
COPY ./downloader ./downloader

# コンテナ起動時にスクリプトを実行
CMD ["python", "downloader/main.py"]