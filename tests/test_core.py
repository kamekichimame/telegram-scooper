import asyncio
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

# Allow importing modules from downloader/
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "downloader"))

# Stub dotenv if not installed in minimal host Python
if "dotenv" not in sys.modules:
    sys.modules["dotenv"] = SimpleNamespace(load_dotenv=lambda *a, **kw: False)

from db import (  # noqa: E402
    Database,
    ITEM_DOWNLOADED,
    ITEM_FAILED,
    ITEM_SUCCESS,
    SCHEMA_VERSION,
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_PENDING,
    STORAGE_LOCAL,
    STORAGE_RCLONE,
    to_iso,
)
from rclone_manager import RcloneManager, sync_storage_with_db  # noqa: E402


class FakeMsg:
    def __init__(self, msg_id, text=None, grouped_id=None, date=None):
        self.id = msg_id
        self.message = text
        self.grouped_id = grouped_id
        self.date = date or datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)


class TestDatabaseAndSync(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.download_dir = os.path.join(self.tmp.name, "downloads")
        os.makedirs(self.download_dir, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_v1_to_v2_migration(self):
        os.makedirs(self.state_dir, exist_ok=True)
        db_path = Path(self.state_dir) / "state.db"
        conn = sqlite3.connect(str(db_path))
        conn.executescript(
            """
            CREATE TABLE schema_version (version INTEGER NOT NULL);
            INSERT INTO schema_version VALUES (1);
            CREATE TABLE messages (
                chat_id TEXT NOT NULL,
                message_id INTEGER NOT NULL,
                message_date TEXT NOT NULL,
                kind TEXT NOT NULL,
                grouped_id INTEGER,
                text TEXT,
                status TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                first_seen_at TEXT NOT NULL,
                last_attempt_at TEXT,
                first_failed_at TEXT,
                last_error TEXT,
                notified_first_failure INTEGER NOT NULL DEFAULT 0,
                notified_final_failure INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, message_id)
            );
            CREATE TABLE media_items (
                chat_id TEXT NOT NULL,
                message_id INTEGER NOT NULL,
                source_message_id INTEGER NOT NULL,
                source_chat TEXT,
                status TEXT NOT NULL,
                file_name TEXT,
                file_size INTEGER,
                error TEXT,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (chat_id, message_id, source_message_id)
            );
            """
        )
        conn.commit()
        conn.close()

        db = Database(chat_id="me", state_dir=self.state_dir)
        db.connect()
        try:
            ver = db.conn.execute("SELECT version FROM schema_version").fetchone()["version"]
            self.assertEqual(ver, SCHEMA_VERSION)
            msg_cols = {r["name"] for r in db.conn.execute("PRAGMA table_info(messages)").fetchall()}
            item_cols = {r["name"] for r in db.conn.execute("PRAGMA table_info(media_items)").fetchall()}
            self.assertIn("forward_from", msg_cols)
            self.assertIn("source_link", msg_cols)
            self.assertIn("text_entities", msg_cols)
            self.assertIn("source_text", item_cols)
            self.assertIn("source_entities", item_cols)
            self.assertIn("mime_type", item_cols)
            self.assertIn("storage_type", item_cols)
            self.assertIn("remote_path", item_cols)
        finally:
            db.close()

    def test_downloaded_state_and_retry_and_delete(self):
        db = Database(chat_id="me", state_dir=self.state_dir)
        db.connect()
        try:
            msg = FakeMsg(101, text="https://t.me/demo/55")
            db.upsert_seen(msg, "url", forward_from="@demo", source_link="https://t.me/demo/55")
            db.record_attempt(
                101,
                [
                    {
                        "source_message_id": 55,
                        "source_chat": "-1001",
                        "source_text": "Original post caption",
                        "mime_type": "video/mp4",
                        "storage_type": STORAGE_RCLONE,
                        "remote_path": None,
                        "status": ITEM_DOWNLOADED,
                        "file_name": "000000101-demo_55.mp4",
                        "file_size": 12345,
                        "error": "upload failed",
                    }
                ],
                success=False,
            )

            dl = db.downloaded_items([101])
            self.assertIn((101, 55), dl)
            self.assertEqual(dl[(101, 55)]["file_name"], "000000101-demo_55.mp4")

            # Mark failed then request retry
            db.mark_status(101, STATUS_FAILED)
            self.assertTrue(db.request_retry(101))
            self.assertEqual(db.get(101)["status"], STATUS_PENDING)

            # Finish upload
            db.record_attempt(
                101,
                [
                    {
                        "source_message_id": 55,
                        "source_chat": "-1001",
                        "source_text": "Original post caption",
                        "mime_type": "video/mp4",
                        "storage_type": STORAGE_RCLONE,
                        "remote_path": "000000101-demo_55.mp4",
                        "status": ITEM_SUCCESS,
                        "file_name": "000000101-demo_55.mp4",
                        "file_size": 12345,
                        "error": None,
                    }
                ],
                success=True,
            )
            self.assertEqual(db.get(101)["status"], STATUS_DONE)

            # Search by source_text and filename
            found = db.list_messages(query="Original post caption")
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]["media_items"][0]["source_text"], "Original post caption")

            # Delete media item removes parent when last item is gone
            deleted_item, parent_deleted = db.delete_media_item(101, 55)
            self.assertIsNotNone(deleted_item)
            self.assertTrue(parent_deleted)
            self.assertIsNone(db.get(101))
        finally:
            db.close()

    def test_remote_sync_prunes_missing_and_respects_safety_valve(self):
        db = Database(chat_id="me", state_dir=self.state_dir)
        db.connect()
        try:
            old_time = datetime(2026, 12, 19, 9, 0, tzinfo=timezone.utc)
            now_time = datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)

            # Seed 6 completed rclone items
            for i in range(1, 7):
                msg = FakeMsg(i, text=f"msg {i}", date=old_time)
                db.upsert_seen(msg, "media")
                db.record_attempt(
                    i,
                    [
                        {
                            "source_message_id": i,
                            "storage_type": STORAGE_RCLONE,
                            "remote_path": f"file_{i}.jpg",
                            "status": ITEM_SUCCESS,
                            "file_name": f"file_{i}.jpg",
                            "file_size": 100,
                            "error": None,
                        }
                    ],
                    success=True,
                    now=old_time,
                )

            class FakeRclone:
                enabled = True

                def __init__(self, files):
                    self._files = set(files)

                async def list_remote_files(self):
                    return set(self._files)

            # Case 1: 1 file deleted remotely -> should prune 1 item & 1 parent message
            r1 = FakeRclone({f"file_{i}.jpg" for i in range(2, 7)})
            s1 = asyncio.run(sync_storage_with_db(db, rclone_manager=r1, download_dir=None, now=now_time))
            self.assertFalse(s1["safety_aborted"])
            self.assertEqual(s1["deleted_items"], 1)
            self.assertEqual(s1["deleted_messages"], 1)
            self.assertIsNone(db.get(1))

            # Case 2: All remaining 5 missing -> safety valve triggers when force=False
            r_empty = FakeRclone(set())
            s2 = asyncio.run(sync_storage_with_db(db, rclone_manager=r_empty, download_dir=None, force=False, now=now_time))
            self.assertTrue(s2["safety_aborted"])
            self.assertEqual(s2["deleted_items"], 0)
            self.assertIsNotNone(db.get(2))

            # Case 3: force=True bypasses safety valve
            s3 = asyncio.run(sync_storage_with_db(db, rclone_manager=r_empty, download_dir=None, force=True, now=now_time))
            self.assertFalse(s3["safety_aborted"])
            self.assertEqual(s3["deleted_items"], 5)
            self.assertEqual(s3["deleted_messages"], 5)
        finally:
            db.close()

    def test_rclone_manager_targets(self):
        rm1 = RcloneManager(remote="gdrive-crypt:", config_path="/nonexistent")
        self.assertEqual(rm1.remote_target("001-a.jpg"), "gdrive-crypt:001-a.jpg")
        rm2 = RcloneManager(remote="gdrive-crypt:tg/media/", config_path="/nonexistent")
        self.assertEqual(rm2.remote_target("/001-a.jpg"), "gdrive-crypt:tg/media/001-a.jpg")
        self.assertEqual(rm2.serve_url("001-a b.jpg"), "http://127.0.0.1:8081/001-a%20b.jpg")

    def test_entities_serialization_and_storage(self):
        import json
        # Stub minimal telethon classes when running outside container
        if "telethon" not in sys.modules:
            tl_types = SimpleNamespace(
                MessageMediaPhoto=type("MessageMediaPhoto", (), {}),
                MessageMediaDocument=type("MessageMediaDocument", (), {}),
                DocumentAttributeFilename=type("DocumentAttributeFilename", (), {}),
                PeerUser=type("PeerUser", (), {}),
                PeerChannel=type("PeerChannel", (), {}),
            )
            sys.modules["telethon"] = SimpleNamespace(tl=SimpleNamespace(types=tl_types))
            sys.modules["telethon.tl"] = SimpleNamespace(types=tl_types)
            sys.modules["telethon.tl.types"] = tl_types

        from utils import serialize_entities

        class MessageEntityBold:
            def __init__(self, offset, length):
                self.offset = offset
                self.length = length

        class MessageEntityBlockquote:
            def __init__(self, offset, length, collapsed=False):
                self.offset = offset
                self.length = length
                self.collapsed = collapsed

        class MessageEntityTextUrl:
            def __init__(self, offset, length, url):
                self.offset = offset
                self.length = length
                self.url = url

        class MessageEntityHashtag:
            def __init__(self, offset, length):
                self.offset = offset
                self.length = length

        raw = serialize_entities([
            MessageEntityBold(3, 5),
            MessageEntityBlockquote(10, 20, collapsed=True),
            MessageEntityTextUrl(35, 6, "https://example.com"),
            MessageEntityHashtag(42, 4),
        ])
        parsed = json.loads(raw)
        self.assertEqual(len(parsed), 4)
        self.assertEqual(parsed[0], {"t": "bold", "o": 3, "l": 5})
        self.assertEqual(parsed[1], {"t": "blockquote", "o": 10, "l": 20, "collapsed": True})
        self.assertEqual(parsed[2], {"t": "text_url", "o": 35, "l": 6, "url": "https://example.com"})
        self.assertEqual(parsed[3], {"t": "hashtag", "o": 42, "l": 4})

        db = Database(chat_id="me", state_dir=self.state_dir)
        db.connect()
        try:
            msg = FakeMsg(500, text="🌅 テスト引用 https://example.com #写真")
            db.upsert_seen(msg, "media", text_entities=raw)
            rows = db.list_messages(query="#写真")
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["text_entities"], raw)
        finally:
            db.close()

    def test_database_revision_tracks_local_and_external_writes(self):
        db1 = Database(chat_id="me", state_dir=self.state_dir)
        db2 = Database(chat_id="me", state_dir=self.state_dir)
        db1.connect()
        db2.connect()
        try:
            rev0 = db1.get_revision()
            self.assertEqual(db1.get_revision(), rev0)

            # In-process write bumps revision
            db1.upsert_seen(FakeMsg(701, text="hello"), "media")
            rev1 = db1.get_revision()
            self.assertNotEqual(rev1, rev0)

            # External connection write bumps PRAGMA data_version on db1
            db2.upsert_seen(FakeMsg(702, text="from-other-conn"), "media")
            rev2 = db1.get_revision()
            self.assertNotEqual(rev2, rev1)
        finally:
            db2.close()
            db1.close()

    def test_webui_static_cache_busting(self):
        # Stub FastAPI/httpx if not installed in minimal host Python
        for mod_name in ("httpx", "fastapi", "fastapi.responses", "fastapi.staticfiles"):
            if mod_name not in sys.modules:
                sys.modules[mod_name] = SimpleNamespace(
                    FastAPI=object,
                    HTTPException=Exception,
                    Query=lambda *a, **kw: None,
                    Request=object,
                    FileResponse=object,
                    HTMLResponse=object,
                    JSONResponse=object,
                    StreamingResponse=object,
                    StaticFiles=object,
                )

        from webui import _compute_static_version, _render_index_html

        static_dir = Path(self.tmp.name) / "static"
        static_dir.mkdir(parents=True, exist_ok=True)
        (static_dir / "styles.css").write_text("body { color: #fff; }", encoding="utf-8")
        (static_dir / "app.js").write_text("console.log('v1');", encoding="utf-8")
        (static_dir / "favicon.svg").write_text("<svg></svg>", encoding="utf-8")
        (static_dir / "index.html").write_text(
            '<link rel="icon" type="image/svg+xml" href="/static/favicon.svg" />'
            '<link rel="stylesheet" href="/static/styles.css" />'
            '<script type="module" src="/static/app.js"></script>',
            encoding="utf-8",
        )

        ver1 = _compute_static_version(static_dir)
        html1 = _render_index_html(static_dir)
        self.assertIn(f'href="/static/favicon.svg?v={ver1}"', html1)
        self.assertIn(f'href="/static/styles.css?v={ver1}"', html1)
        self.assertIn(f'src="/static/app.js?v={ver1}"', html1)

        (static_dir / "styles.css").write_text("body { color: #000; }", encoding="utf-8")
        ver2 = _compute_static_version(static_dir)
        self.assertNotEqual(ver1, ver2)
        html2 = _render_index_html(static_dir)
        self.assertIn(f'href="/static/styles.css?v={ver2}"', html2)


if __name__ == "__main__":
    unittest.main()
