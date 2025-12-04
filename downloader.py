from telethon import TelegramClient, events
from telethon.tl.types import MessageMediaPhoto, MessageMediaDocument, DocumentAttributeFilename, PeerChannel
import os, re
import time
import asyncio
import mimetypes  # 拡張子推定用
from pathlib import Path
from dotenv import load_dotenv

# .env読み込み
load_dotenv()

# 設定
api_id = int(os.getenv('API_ID'))
api_hash = os.getenv('API_HASH')
phone = os.getenv('PHONE')
chat_id = os.getenv('CHAT_ID', 'me')  # デフォルト 'me (Saved Messages)'
download_dir = './downloads'  # ダウンロードフォルダ
session_path = Path('./session')
PROGRESS_LOG_INTERVAL = 60  # 進捗ログの表示間隔（秒）
SYSTEM_NAME = "ADM System"  # メッセージ冒頭のシステム名（変更可能）
#SYSTEM_NAME = "ᴬᴰᴹ ˢʸˢᵗᵉᵐ"


def get_file_extension(media):
    """メディアの拡張子をmime_typeから推定（手動マッピング強化）"""
    if isinstance(media, MessageMediaPhoto):
        return '.jpg'
    elif isinstance(media, MessageMediaDocument):
        mime = media.document.mime_type.lower()
        # 手動マッピング（mimetypesの弱点を補う）
        mime_to_ext = {
            'audio/mpeg': '.mp3',
            'audio/wav': '.wav',
            'audio/ogg': '.ogg',  # OGGは.ogaだが、.oggも対応
            'audio/mp3': '.mp3',
            'video/mp4': '.mp4',
            'video/avi': '.avi',
            'video/mp2t': '.ts',
            'application/pdf': '.pdf',
            'application/zip': '.zip',
            'application/x-zip-compressed': '.zip',
            'text/plain': '.txt',
            'image/jpeg': '.jpg',
            'image/png': '.png',
        }
        if mime in mime_to_ext:
            return mime_to_ext[mime]
        # mimetypesフォールバック（MP3など成功するもの用）
        ext = mimetypes.guess_extension(media.document.mime_type)
        if ext:
            return ext
        # substringマッチで追加カバー（例: 'wav' in mime）
        if 'wav' in mime:
            return '.wav'
        if 'mp3' in mime:
            return '.mp3'
        if 'pdf' in mime:
            return '.pdf'
        if 'ts' in mime or 'mp2t' in mime:
            return '.ts'
        return '.bin'  # 最終フォールバック
    return '.bin'


def get_filename(media, message, is_url=False, channel_id=None, msg_id=None):
    """オリジナルファイル名を取得（転送元ID使用、timestampなし）"""
    if is_url and channel_id and msg_id:
        # URLメッセージの場合: チャンネルID + メッセージIDでprefix
        prefix = f"{channel_id}_{msg_id}"
    else:
        # 通常の転送判定（チャンネル/グループ/ユーザー/botから）
        if message.forward and message.forward.from_id:
            from_id = message.forward.from_id
            if hasattr(from_id, 'channel_id'):  # チャンネル/グループ
                channel_id = abs(from_id.channel_id)
                forward_msg_id = message.forward.channel_post  # 転送元メッセージID (int)
                prefix = f"{channel_id}_{forward_msg_id}"
            else:  # ユーザー/bot
                entity_id = from_id.user_id  # bot/ユーザーのID
                # forward.id が利用できない場合のフォールバック
                forward_msg_id = getattr(message.forward, 'saved_from_msg_id', getattr(message.forward, 'id', message.id))  # 安全取得
                prefix = f"{entity_id}_{forward_msg_id}"
        else:
            msg_id = message.id
            prefix = f"saved_{msg_id}"
    
    ext = get_file_extension(media)
    
    # original_filename取得（Document限定）
    original_base = None
    if isinstance(media, MessageMediaDocument):
        for attr in media.document.attributes:
            if isinstance(attr, DocumentAttributeFilename):
                full_name = attr.file_name
                # 拡張子を直接抜く（originalに拡張子付いてる場合）
                original_base, file_ext = os.path.splitext(full_name)
                if file_ext:  # 拡張子があればoriginal_baseをベースに、extを無視して統一
                    ext = file_ext
                else:
                    original_base = full_name  # 拡張子なしならそのまま
                break
        else:
            original_base = None  # 属性なし
    
    # Photoや不明時はoriginal_base=None
    if isinstance(media, MessageMediaPhoto):
        original_base = None
    
    # original可: prefix + original_base + ext
    if original_base:
        return f"{prefix}_{original_base}{ext}"
    else:
        # original不可: prefix + ext (timestampなし)
        return f"{prefix}{ext}"

# グローバル進捗トラッカー（ファイルごとのデータ保持）
progress_data = {}  # {file_name: {'current': 0, 'total': 0, 'start_time': float}}
last_overall_log_time = 0  # 全体ログの最終時刻（同期用）


def log_file_progress(file_name):
    """単一ファイルの進捗をログ出力"""
    if file_name not in progress_data or progress_data[file_name]['total'] == 0:
        return
    data = progress_data[file_name]
    percent = (data['current'] / data['total']) * 100
    received_mb = data['current'] / (1024 * 1024)
    total_mb = data['total'] / (1024 * 1024)
    print(f"Progress for {file_name}: {percent:.1f}% ({received_mb:.1f}/{total_mb:.1f} MB)")


def log_all_active_progresses():
    """全アクティブファイルの進捗をまとめてログ出力（同期時刻用）"""
    global last_overall_log_time
    current_time = time.time()
    if current_time - last_overall_log_time < PROGRESS_LOG_INTERVAL or len(progress_data) == 0:
        return  # 間隔未達 or アクティブなし時はスキップ
    
    print(f"=== Progress Update at {time.strftime('%H:%M:%S')} ===")
    for file_name in list(progress_data.keys()):
        log_file_progress(file_name)
    print("=== End Progress Update ===")
    last_overall_log_time = current_time


async def progress_hook(current, total, file_name):
    """ダウンロード進捗コールバック（ファイルごと更新 + 全体同期ログ）"""
    if file_name not in progress_data:
        progress_data[file_name] = {'current': 0, 'total': 0, 'start_time': time.time()}
    
    progress_data[file_name]['current'] = current
    if total > 0:
        progress_data[file_name]['total'] = total
    
    # 初回(0%)時は即時個別ログ
    if current == 0:
        log_file_progress(file_name)
    
    # 同期ログチェック（hookごとに全体更新）
    log_all_active_progresses()
    
    # 完了時: 個別100%ログ + dict削除
    if total > 0 and current >= total:
        # log_file_progress(file_name)  # 100%表示をコメントアウトして重複回避
        print(f"Progress for {file_name}: Download complete!")
        del progress_data[file_name]


def detect_url_message(message):
    if message:
        # プライベート: https://t.me/c/\d+/\d+
        private_match = re.match(r'https://t\.me/c/(\d+)/(\d+)', message.text)
        # 公開: https://t.me/[\w+]+/\d+
        public_match = re.match(r'https://t\.me/([\w]+)/(\d+)', message.text)

        if private_match or public_match:
            return (private_match, public_match)
        else:
            return False
    else:
        return False


async def handle_url_message(client, message, channel_id, msg_id, is_public=False):
    """URLメッセージからチャンネルメッセージを取得しメディアをダウンロード（公開/プライベート対応）"""
    url_text = message.text or message.message  # 送信されたURLテキストを保持
    try:
        if is_public:
            # 公開チャンネル: usernameでエンティティ取得
            entity = await client.get_entity(channel_id)  # username文字列を渡す
        else:
            # プライベート: PeerChannelでID指定
            entity = await client.get_entity(PeerChannel(channel_id))
        
        # メッセージ取得（idsをリストで指定 + limit=1で単一メッセージのみ）
        target_messages = await client.get_messages(entity, ids=[msg_id], limit=1)
        if not target_messages or len(target_messages) == 0:
            print(f"Message not found: channel {channel_id}, id {msg_id}")
            return
        
        target_message = target_messages[0]  # リストから単一メッセージ取得
        
        print(f"Processing URL message: channel {channel_id}, id {msg_id} (public: {is_public})")
        
        # albumチェック
        if target_message.grouped_id:
            # albumメッセージを取得
            album_messages = await client.get_messages(entity, min_id=target_message.id - 10, max_id=target_message.id + 10, limit=20)
            album_messages = [m for m in album_messages if m.grouped_id == target_message.grouped_id and m.media]
            if not album_messages:
                print("No album media found")
                return
            await process_message_media(client, album_messages, url_message=message, is_url=True, channel_id=channel_id, msg_id=msg_id, original_url=url_text)
        else:
            if not target_message.media or not isinstance(target_message.media, (MessageMediaPhoto, MessageMediaDocument)):
                print("No media in URL message")
                return
            await process_message_media(client, [target_message], url_message=message, is_url=True, channel_id=channel_id, msg_id=msg_id, original_url=url_text)
    except Exception as e:
        print(f"Error processing URL: {e}")
        failed_files = [f"URL error: {str(e)}"]
        total_media = 1
        await send_completion_notification(client, [message], 0, [], [], failed_files, [], total_media, is_url=True, original_url=url_text)


async def download_single_media(client, message, max_retries=3, channel_id=None, msg_id=None):
    """単一メディアをダウンロードし、ファイル名を返す（全タイプ対応、進捗ログ + リトライ追加）"""
    if not message.media:
        return None, None, None  # file_name, error, status (success/failed/skipped)
    
    if not os.path.exists(download_dir):
        os.makedirs(download_dir)
    
    # URLメッセージの場合のprefix調整
    is_url = channel_id is not None and msg_id is not None
    original_fn = get_filename(message.media, message, is_url=is_url, channel_id=channel_id, msg_id=msg_id)
    file_name = original_fn
    
    file_path = os.path.join(download_dir, file_name)
    
    # 既存ファイルチェック: 存在したらスキップ
    if os.path.exists(file_path):
        print(f"File already exists, skipping: {file_name}")
        return file_name, None, "skipped"  # スキップステータス
    
    error_msg = None
    for attempt in range(1, max_retries + 1):
        try:
            # 進捗hook用: dict初期化（リトライ時はcurrent=0リセット）
            progress_data[file_name] = {'current': 0, 'total': 0, 'start_time': time.time()}
            await message.download_media(file=file_path, progress_callback=lambda current, total: asyncio.create_task(progress_hook(current, total, file_name)))
            # 完了確認（dict削除はhook内で）
            return file_name, None, "success"  # 成功
        except Exception as e:
            print(f"Download attempt {attempt}/{max_retries} failed for message {message.id}: {e}")
            # dictクリア（リトライ失敗時）
            if file_name in progress_data:
                del progress_data[file_name]
            if attempt < max_retries:
                await asyncio.sleep(30)  # 30秒待機
            else:
                error_msg = f"message {message.id} - {str(e)}"
                print(f"Download failed permanently for message {message.id}: {e}")
                return None, error_msg, "failed"
    
    return None, None, "failed"  # 念のため


async def process_media_group(client, messages, channel_id=None, msg_id=None, is_url=False):
    """albumのメディア群を処理（全メディア並行ダウンロード + ファイルリスト収集）"""
    completed_files = [] # 成功ファイル
    skipped_files = [] # スキップファイル
    failed_files = [] # 失敗ファイル
    successful_messages = [] # 成功メッセージをトラック（削除用、スキップ除外）
    success_count = 0 # 成功数のみ
   
    # 並行ダウンロードタスク作成（メッセージと紐づけ）
    download_tasks = []
    for msg in messages:
        if msg.media and isinstance(msg.media, (MessageMediaPhoto, MessageMediaDocument)):
            # 全タイプ対応（フィルタなし）
            task = download_single_media(client, msg, channel_id=channel_id, msg_id=msg_id)
            download_tasks.append((msg, task)) # msgとタスクをペア
   
    # gatherで並行実行
    results = await asyncio.gather(*[task for _, task in download_tasks], return_exceptions=True)
   
    for (msg, _), result in zip(download_tasks, results):
        if isinstance(result, Exception):
            # gather例外時はエラー扱い
            failed_files.append(f"message {msg.id} - Unexpected error: {str(result)}")
        else:
            file_name, error, status = result
            if status == "success":
                completed_files.append(file_name)
                success_count += 1
                successful_messages.append(msg) # 成功msgのみ追加（削除対象）
            elif status == "skipped":
                skipped_files.append(file_name)
            elif status == "failed":
                failed_files.append(error)
   
    # 全体完了後: 残dictクリア（念のため）
    global last_overall_log_time
    if len(progress_data) == 0:
        last_overall_log_time = 0
   
    return success_count, completed_files, skipped_files, failed_files, successful_messages, len(download_tasks) # success_countのみカウント

async def process_message_media(client, messages, url_message=None, is_url=False, channel_id=None, msg_id=None, original_url=None):
    """メッセージメディアを処理（ダウンロード、通知、削除の共通関数）"""
    first_msg = messages[0]
   
    # メディアチェック
    if not any(isinstance(m.media, (MessageMediaPhoto, MessageMediaDocument)) for m in messages):
        print("No media in messages")
        return
   
    # album判定
    is_album = len(messages) > 1 or messages[0].grouped_id is not None
   
    if is_album:
        # album処理
        count, completed_files, skipped_files, failed_files, successful_messages, total_media = await process_media_group(client, messages, channel_id=channel_id, msg_id=msg_id, is_url=is_url)
    else:
        # 単一メディア処理
        downloaded, error, status = await download_single_media(client, messages[0], channel_id=channel_id, msg_id=msg_id)
        if status == "success":
            count = 1
            completed_files = [downloaded]
            skipped_files = []
            failed_files = []
            successful_messages = messages # URL時以外はmessages[0]
            total_media = 1
        elif status == "skipped":
            count = 0
            completed_files = []
            skipped_files = [downloaded]
            failed_files = []
            total_media = 1
            successful_messages = messages # スキップ時も削除
        elif status == "failed":
            count = 0
            completed_files = []
            skipped_files = []
            failed_files = [error]
            total_media = 1
            successful_messages = []
        else:
            return # 無効
   
    # URLメッセージの場合、削除対象をURLメッセージに変更
    if url_message:
        successful_messages = [url_message] if successful_messages else []
   
    await send_completion_notification(client, messages, count, completed_files, skipped_files, failed_files, successful_messages, total_media, is_url=is_url, original_url=original_url)
    await delete_successful_messages(client, successful_messages)


async def send_completion_notification(client, messages, count, completed_files, skipped_files, failed_files, successful_messages, total_media, is_url=False, original_url=None):
    """ダウンロード完了通知を送信（エラー追加対応、コードブロック file list、Markdown形式）"""
    # process_result判定
    num_failed = len(failed_files)
    num_skipped = len(skipped_files)
    if num_failed == 0 and num_skipped == 0:
        process_result = f"Download completed ({count}/{total_media})"
        emoji = "✅"
    elif num_failed == 0 and num_skipped > 0:
        process_result = f"Partially skipped ({count}/{total_media})"
        emoji = "ℹ️"
    elif num_failed > 0 and (count + num_skipped) > 0:
        process_result = f"Partially failed ({count}/{total_media})"
        emoji = "⚠️"
    else:
        process_result = f"Download failed ({num_failed}/{total_media})"
        emoji = "❌"
    
    notify_text = f"[{SYSTEM_NAME}]\n{emoji} {process_result}"
    
    # 成功ファイルリスト
    if completed_files:
        notify_text += "\n```Completed\n" + "\n".join(completed_files) + "\n```"
    
    # スキップファイルリスト
    if skipped_files:
        notify_text += "\n```Skipped\n" + "\n".join(skipped_files) + "\n```"
    
    # 失敗ファイルリスト
    if failed_files:
        notify_text += "\n```Failed\n" + "\n".join(failed_files) + "\n```"
    
    # 転送/URL判定（すべて成功時のみOriginal message追加）
    first_msg = messages[0]
    if num_failed == 0:
        if original_url:
            # URL成功時
            notify_text += f"\nOriginal message: {original_url}"
        elif first_msg.forward and first_msg.forward.from_id and hasattr(first_msg.forward.from_id, 'channel_id'):
            # 転送成功時
            channel_id = abs(first_msg.forward.from_id.channel_id)
            forward_msg_id = first_msg.forward.channel_post  # int値
            url = f"https://t.me/c/{channel_id}/{forward_msg_id}"
            notify_text += f"\nOriginal message: {url}"
    
    await client.send_message(chat_id, notify_text, parse_mode='md')  # Markdown V1有効化
    print(f"Notification sent for group (completed: {count}, skipped: {num_skipped}, failed: {num_failed}/{total_media})")

async def delete_successful_messages(client, successful_messages):
    """成功メッセージを削除"""
    for msg in successful_messages:
        try:
            await msg.delete()
            print(f"Deleted message {msg.id} (download success)")
        except Exception as e:
            print(f"Failed to delete message {msg.id}: {e}")

async def main():
    session_dir = Path(__file__).parent / 'session'
    session_path = session_dir / 'tgclient.session'
    session_dir.mkdir(parents=True, exist_ok=True) # セッション保存用の親ディレクトリ作成（初回のみ）
    client = TelegramClient(session_path, api_id, api_hash)
    await client.start(phone=phone) # 初回認証
   
    print("Monitoring Saved Messages for new media... (Press Ctrl+C to stop)")
   
    # 単一メディア（grouped_id=None）ハンドラ
    @client.on(events.NewMessage(chats=chat_id, func=lambda e: e.grouped_id is None))
    async def single_handler(event):
        message = event.message

        if message.media:
            if isinstance(message.media, (MessageMediaPhoto, MessageMediaDocument)):
                print(f"Message received (id: {message.id}) - Single media detected")
                await process_message_media(client, [message])
            # 拡張: 他のドキュメントメディアも含む場合（例: 一般ファイル）
            elif isinstance(message.media, MessageMediaDocument) and message.document:  # 一般ドキュメント対応
                print(f"Message received (id: {message.id}) - Single document detected")
                await process_message_media(client, [message])
        
        # URLチェック（チャンネルURL形式）
        elif message.text and detect_url_message(message):
            private_match, public_match = detect_url_message(message)
            
            if private_match:
                print(f"Message received (id: {message.id}) - Private channel URL detected")
                channel_id_str, msg_id_str = private_match.groups()
                channel_id = int(channel_id_str)
                msg_id = int(msg_id_str)
                is_public = False
            elif public_match:
                print(f"Message received (id: {message.id}) - Public channel URL detected")
                username, msg_id_str = public_match.groups()
                msg_id = int(msg_id_str)
                # usernameを一時IDとして扱う（実際のダウンロード時はget_entityでエンティティ取得）
                channel_id = username  # 文字列としてprefixに使用
                is_public = True
            
            # handle_url_message呼び出し（公開/プライベート共通）
            if private_match or public_match:
                await handle_url_message(client, message, channel_id, msg_id, is_public)
                return  # URL処理後、終了（メディアチェックスキップ）

        else:
            print(f"Message received (id: {message.id}) - No media or URL in message")
   
    # album（複数メディア/ファイル）ハンドラ
    @client.on(events.Album(chats=chat_id))
    async def album_handler(event):
        messages = event.messages
        first_msg_id = messages[0].id
        print(f"Message received (id: {first_msg_id}) - Album detected") # 新規メッセージログ（album用）
        await process_message_media(client, messages)
   
    await client.run_until_disconnected()

if __name__ == '__main__':
    asyncio.run(main())