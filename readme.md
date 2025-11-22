ビルド:
```
docker build -t telegram-downloader .
```

ホスト準備（空ディレクトリ作成）:
```
mkdir -p session
```

初回起動:
```
docker run -it --restart unless-stopped \
  -v $(pwd)/session:/app/session \
  -v $HOME/mountpoint:/app/downloads \
  --name tg-downloader telegram-downloader
```

2回目以降の起動:
```
docker start downloader
```