ビルド:
```docker build -t telegram-downloader .```

実行:
```docker run -d --restart unless-stopped --name tg-downloader telegram-downloader```