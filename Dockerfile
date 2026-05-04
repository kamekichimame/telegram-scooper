FROM python:3.14-slim

# 作業ディレクトリを設定
WORKDIR /app

# 依存関係をインストール
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ソースコードと.envをコピー（.envはビルド時に機密情報を含めて提供）
COPY . .

# コンテナ起動時にスクリプトを実行
CMD ["python", "downloader/downloader.py"]