from telethon import TelegramClient, events
from telethon.tl.types import MessageMediaPhoto, MessageMediaDocument, DocumentAttributeFilename, PeerChannel
from telethon.tl.functions.channels import GetFullChannelRequest  # コメントURL対応で追加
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


class MessageWithFakeForward:
    """forward.post_author を強制的に設定するためのラッパー"""
    def __init__(self, message, fake_username):
        self._msg = message
        self._fake_username = fake_username[1:] if fake_username.startswith('@') else fake_username  # @なしで保存

    def __getattr__(self, name):
        # すべての属性は元のmessageに委譲
        return getattr(self._msg, name)

    @property
    def forward(self):
        # forward が存在しなければ新規作成、存在すれば post_author を上書き
        if not hasattr(self._msg, 'forward') or self._msg.forward is None:
            from telethon.tl.types import MessageFwdHeader
            fake_fwd = MessageFwdHeader(
                from_id=None,
                date=None,
                channel_post=None,
                post_author=self._fake_username,
                saved_from_peer=None,
                saved_from_msg_id=None
            )
            return fake_fwd
        else:
            # 既存のforwardにpost_authorだけ強制上書き（プロパティで実現）
            class PatchedForward:
                def __init__(self, orig, username):
                    self._orig = orig
                    self._username = username
                def __getattr__(self, name):
                    return getattr(self._orig, name)
                @property
                def post_author(self):
                    return self._username
            return PatchedForward(self._msg.forward, self._fake_username)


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


def get_filename(media, message):
    """
    ファイル名生成：message.forward.post_author を最優先で取得
    （handle_url_message で事前に username を強制設定しているため、常に正しい値が入る）
    """
    # 転送情報がある場合、またはURL経由で強制設定された post_author を使用
    if message.forward and message.forward.post_author:
        # post_author は通常 "@" なしで入っているので、@ を付与
        username = message.forward.post_author.strip()
        if not username.startswith('@'):
            username = '@' + username
        
        # メッセージIDは channel_post か saved_from_msg_id か message.id の順で取得
        msg_id = (getattr(message.forward, 'channel_post', None) or
                  getattr(message.forward, 'saved_from_msg_id', None) or
                  message.id)
        prefix = f"{username}_{msg_id}"
    
    # forward があるが post_author がない場合（署名なしチャンネルなど）
    elif message.forward and message.forward.from_id:
        from_id = message.forward.from_id
        if hasattr(from_id, 'channel_id'):
            channel_id = abs(from_id.channel_id)
            msg_id = (getattr(message.forward, 'channel_post', None) or
                      getattr(message.forward, 'saved_from_msg_id', None) or
                      message.id)
            prefix = f"channel_{channel_id}_{msg_id}"
        else:
            entity_id = from_id.user_id
            msg_id = getattr(message.forward, 'saved_from_msg_id', message.id)
            prefix = f"user_{entity_id}_{msg_id}"
    
    # 転送でない（Saved Messagesに直接送信）
    else:
        prefix = f"saved_{message.id}"
    
    # 拡張子取得
    ext = get_file_extension(media)

    # original_filename 取得
    original_base = None
    if isinstance(media, MessageMediaDocument):
        for attr in media.document.attributes:
            if isinstance(attr, DocumentAttributeFilename):
                full_name = attr.file_name
                original_base, file_ext = os.path.splitext(full_name)
                if file_ext:
                    ext = file_ext
                else:
                    original_base = full_name
                break
    if isinstance(media, MessageMediaPhoto):
        original_base = None

    # ファイル名組み立て
    if original_base:
        return f"{prefix}_{original_base}{ext}"
    else:
        # original名なし → ローカル message.id で完全ユニーク化
        return f"{prefix}_{message.id}{ext}"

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
    """
    メッセージテキストからTelegram URLを検出し、マッチ結果の4タプルを返す。

    戻り値: (comment_private_match, comment_public_match, private_match, public_match)
    いずれにも一致しない場合は False を返す。

    対応パターン（優先順：コメント > 通常）:
      [1] コメント・プライベート: https://t.me/c/<channel_id>/<post_id>?comment=<comment_id>
      [2] コメント・公開       : https://t.me/<username>/<post_id>?comment=<comment_id>
      [3] 通常・プライベート   : https://t.me/c/<channel_id>/<post_id>
      [4] 通常・公開           : https://t.me/<username>/<post_id>
    """
    if not message or not message.text:
        return False

    text = message.text.strip()

    # --- [1] コメント・プライベート ---
    comment_private_match = re.match(
        r'https://t\.me/c/(\d+)/(\d+)\?comment=(\d+)', text
    )
    # --- [2] コメント・公開 ---
    comment_public_match = re.match(
        r'https://t\.me/([\w]+)/(\d+)\?comment=(\d+)', text
    )
    # --- [3] 通常・プライベート（コメントなし） ---
    private_match = re.match(
        r'https://t\.me/c/(\d+)/(\d+)$', text
    )
    # --- [4] 通常・公開（コメントなし） ---
    public_match = re.match(
        r'https://t\.me/([\w]+)/(\d+)$', text
    )

    if comment_private_match or comment_public_match or private_match or public_match:
        return (comment_private_match, comment_public_match, private_match, public_match)

    return False


async def handle_url_message(client, message, channel_id, msg_id, is_public=False):
    try:
        if is_public:
            entity = await client.get_entity(channel_id)
        else:
            entity = await client.get_entity(PeerChannel(int(channel_id)))

        result = await client.get_messages(entity, ids=msg_id)
        if result is None:
            print(f"Message not found: {channel_id}/{msg_id}")
            return
        
        target_message = result[0] if isinstance(result, list) else result

        # 公開チャンネルの場合、usernameを強制的に付与（ラッパーで実現）
        messages_to_process = [target_message]
        if is_public:
            username = channel_id if channel_id.startswith('@') else f"@{channel_id}"
            print(f"[DEBUG] Forcing username via wrapper: {username}")
            # ラッパーで包んで渡す
            messages_to_process = [MessageWithFakeForward(target_message, username)]

            # アルバム処理もラッパーで包む
            if getattr(target_message, 'grouped_id', None):
                album_raw = await client.get_messages(
                    entity, min_id=target_message.id-20, max_id=target_message.id+20, limit=50
                )
                album_msgs = [
                    m for m in album_raw
                    if m.grouped_id == target_message.grouped_id and m.media
                ]
                messages_to_process = [MessageWithFakeForward(m, username) for m in album_msgs]
        
        await process_message_media(
            client,
            messages_to_process,
            url_message=message,
            is_url=True,
            original_url=message.text
        )

    except Exception as e:
        print(f"Error processing URL: {e}")
        import traceback
        traceback.print_exc()
        await client.send_message(chat_id, f"[ADM System]\nError: URL処理失敗\n`{e}`", parse_mode='md')


async def handle_comment_url_message(client, message, channel_id, post_id, comment_id, is_public=False):
    """
    コメントURL（例: https://t.me/xfuliji/344?comment=16934）を処理する。

    コメントはチャンネル本体ではなく、チャンネルにリンクされた
    ディスカッショングループ（スーパーグループ）に投稿される。
    そのため以下の手順でメッセージを取得する：
      1. チャンネルエンティティを取得
      2. GetFullChannelRequest でリンク先の linked_chat_id（ディスカッショングループ）を取得
      3. ディスカッショングループから comment_id のメッセージを取得
      4. ファイル名用に元チャンネルの username を付与してダウンロード
    """
    try:
        # --- 1. チャンネルエンティティ取得 ---
        if is_public:
            entity = await client.get_entity(channel_id)
        else:
            entity = await client.get_entity(PeerChannel(int(channel_id)))

        # --- 2. リンク済みディスカッショングループのIDを取得 ---
        full_channel = await client(GetFullChannelRequest(entity))
        linked_chat_id = full_channel.full_chat.linked_chat_id

        if not linked_chat_id:
            msg = "このチャンネルにはディスカッショングループが設定されていません"
            print(f"[handle_comment_url] {msg}")
            await client.send_message(
                chat_id,
                f"[{SYSTEM_NAME}]\nError: {msg}\n`{message.text}`",
                parse_mode='md'
            )
            return

        print(f"[handle_comment_url] linked_chat_id={linked_chat_id}, comment_id={comment_id}")

        # --- 3. ディスカッショングループからコメントを取得 ---
        discussion_entity = await client.get_entity(PeerChannel(linked_chat_id))
        result = await client.get_messages(discussion_entity, ids=int(comment_id))
        target_message = result[0] if isinstance(result, list) else result

        if target_message is None or not target_message.media:
            print(f"[handle_comment_url] Comment not found or has no media: comment_id={comment_id}")
            await client.send_message(
                chat_id,
                f"[{SYSTEM_NAME}]\nError: コメントが見つからないか、メディアがありません\n`{message.text}`",
                parse_mode='md'
            )
            return

        # --- 4. ファイル名用 username を元チャンネルに基づいて設定 ---
        if is_public:
            # 公開チャンネルは username をそのまま使用
            username = channel_id if str(channel_id).startswith('@') else f"@{channel_id}"
        else:
            # プライベートチャンネルは channel_id 数値を使用
            username = f"@channel_{channel_id}"

        print(f"[handle_comment_url] Forcing username via wrapper: {username}")
        messages_to_process = [MessageWithFakeForward(target_message, username)]

        # アルバム（grouped_id）対応
        if getattr(target_message, 'grouped_id', None):
            album_raw = await client.get_messages(
                discussion_entity,
                min_id=target_message.id - 20,
                max_id=target_message.id + 20,
                limit=50
            )
            album_msgs = [
                m for m in album_raw
                if m.grouped_id == target_message.grouped_id and m.media
            ]
            messages_to_process = [MessageWithFakeForward(m, username) for m in album_msgs]

        await process_message_media(
            client,
            messages_to_process,
            url_message=message,
            is_url=True,
            original_url=message.text
        )

    except Exception as e:
        print(f"Error processing comment URL: {e}")
        import traceback
        traceback.print_exc()
        await client.send_message(
            chat_id,
            f"[{SYSTEM_NAME}]\nError: コメントURL処理失敗\n`{e}`",
            parse_mode='md'
        )

async def download_single_media(client, message, max_retries=3, channel_id=None, msg_id=None):
    """単一メディアをダウンロードし、ファイル名を返す（全タイプ対応、進捗ログ + リトライ追加）"""
    if not message.media:
        return None, None, None  # file_name, error, status (success/failed/skipped)
    
    os.makedirs(download_dir, exist_ok=True)
    
    # URLメッセージの場合のprefix調整
    is_url = channel_id is not None and msg_id is not None
    original_fn = get_filename(message.media, message)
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


async def process_message_media(client, messages, url_message=None, is_url=False, original_url=None):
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
        count, completed_files, skipped_files, failed_files, successful_messages, total_media = await process_media_group(client, messages, is_url=is_url)
    else:
        # 単一メディア処理
        downloaded, error, status = await download_single_media(client, messages[0])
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
            comment_private_match, comment_public_match, private_match, public_match = detect_url_message(message)

            # --- [1] コメント・プライベート ---
            if comment_private_match:
                print(f"Message received (id: {message.id}) - Private channel comment URL detected")
                channel_id_str, post_id_str, comment_id_str = comment_private_match.groups()
                await handle_comment_url_message(
                    client, message,
                    channel_id=int(channel_id_str),
                    post_id=int(post_id_str),
                    comment_id=int(comment_id_str),
                    is_public=False
                )

            # --- [2] コメント・公開 ---
            elif comment_public_match:
                print(f"Message received (id: {message.id}) - Public channel comment URL detected")
                username, post_id_str, comment_id_str = comment_public_match.groups()
                await handle_comment_url_message(
                    client, message,
                    channel_id=username,
                    post_id=int(post_id_str),
                    comment_id=int(comment_id_str),
                    is_public=True
                )

            # --- [3] 通常・プライベート ---
            elif private_match:
                print(f"Message received (id: {message.id}) - Private channel URL detected")
                channel_id_str, msg_id_str = private_match.groups()
                await handle_url_message(
                    client, message,
                    channel_id=int(channel_id_str),
                    msg_id=int(msg_id_str),
                    is_public=False
                )

            # --- [4] 通常・公開 ---
            elif public_match:
                print(f"Message received (id: {message.id}) - Public channel URL detected")
                username, msg_id_str = public_match.groups()
                await handle_url_message(
                    client, message,
                    channel_id=username,
                    msg_id=int(msg_id_str),
                    is_public=True
                )

        else:
            print(f"Message received (id: {message.id}) - No media or URL in message")
   
    # album（複数メディア/ファイル）ハンドラ
    @client.on(events.Album(chats=chat_id))
    async def album_handler(event):
        messages = event.messages
        first_msg_id = messages[0].id
        
        # grouped_id が存在する場合のみアルバムとして処理（単一メディアは除外）
        if messages[0].grouped_id is None:
            return
        
        print(f"Message received (id: {first_msg_id}) - Album detected")
        await process_message_media(client, messages)
   
    await client.run_until_disconnected()


if __name__ == '__main__':
    asyncio.run(main())