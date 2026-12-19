import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "downloader"))

from db import Database, ITEM_SUCCESS, STORAGE_RCLONE  # noqa: E402
from rclone_manager import RcloneManager, sync_storage_with_db  # noqa: E402


class FakeMsg:
    def __init__(self, msg_id, text=None, date=None):
        self.id = msg_id
        self.message = text
        self.grouped_id = None
        self.date = date or datetime(2026, 12, 19, 8, 0, tzinfo=timezone.utc)


@unittest.skipUnless(shutil.which("rclone"), "rclone binary is required")
class TestRcloneCryptE2E(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.vault_dir = self.base / "encrypted_vault"
        self.staging_dir = self.base / "staging"
        self.state_dir = self.base / "state"
        self.vault_dir.mkdir()
        self.staging_dir.mkdir()
        self.state_dir.mkdir()

        obscured = subprocess.check_output(["rclone", "obscure", "super-secret-pass"], text=True).strip()
        self.conf_path = self.base / "rclone.conf"
        self.conf_path.write_text(
            f"[localvault]\n"
            f"type = local\n\n"
            f"[mycrypt]\n"
            f"type = crypt\n"
            f"remote = localvault:{self.vault_dir}\n"
            f"filename_encryption = standard\n"
            f"password = {obscured}\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_crypt_upload_list_serve_decrypt_and_sync_prune(self):
        asyncio.run(self._run_e2e())

    async def _run_e2e(self):
        import httpx
        from webui import create_app

        rm = RcloneManager(
            remote="mycrypt:",
            config_path=str(self.conf_path),
            serve_port=18081,
        )
        db = Database(chat_id="me", state_dir=str(self.state_dir))
        db.connect()

        payload = b"Hello encrypted Telegram media! " * 100
        staged = self.staging_dir / "000000001-secret.txt"
        staged.write_bytes(payload)

        try:
            # 1. Upload via rclone moveto into crypt remote
            rel = await rm.upload_file(str(staged), "000000001-secret.txt")
            self.assertEqual(rel, "000000001-secret.txt")
            self.assertFalse(staged.exists(), "moveto should remove staged file")

            # Verify ciphertext on disk is encrypted (filename and bytes differ)
            vault_files = list(self.vault_dir.iterdir())
            self.assertEqual(len(vault_files), 1)
            self.assertNotEqual(vault_files[0].name, "000000001-secret.txt")
            self.assertNotEqual(vault_files[0].read_bytes(), payload)

            # 2. List remote files via rclone lsf (decrypted filenames)
            listed = await rm.list_remote_files()
            self.assertIn("000000001-secret.txt", listed)

            # Record in DB (timestamp older than grace period)
            old = datetime(2026, 12, 19, 8, 0, tzinfo=timezone.utc)
            db.upsert_seen(FakeMsg(1, text="crypt test", date=old), "media", now=old)
            db.record_attempt(
                1,
                [
                    {
                        "source_message_id": 1,
                        "mime_type": "text/plain",
                        "storage_type": STORAGE_RCLONE,
                        "remote_path": rel,
                        "status": ITEM_SUCCESS,
                        "file_name": "000000001-secret.txt",
                        "file_size": len(payload),
                        "error": None,
                    }
                ],
                success=True,
                now=old,
            )

            # 3. Start internal rclone serve http and fetch decrypted bytes + Range via FastAPI
            await rm.start_serve_http()
            await asyncio.sleep(0.8)

            app = create_app(db, rclone_manager=rm, download_dir=str(self.base / "dl"))
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                r_full = await client.get("/api/media/1/1")
                self.assertEqual(r_full.status_code, 200)
                self.assertEqual(r_full.content, payload)

                r_range = await client.get("/api/media/1/1", headers={"Range": "bytes=0-15"})
                self.assertEqual(r_range.status_code, 206)
                self.assertEqual(r_range.content, payload[:16])

            # 4. Delete encrypted file externally and verify sync_storage_with_db prunes DB
            vault_files[0].unlink()
            summary = await sync_storage_with_db(
                db,
                rclone_manager=rm,
                download_dir=None,
                now=old + timedelta(hours=1),
            )
            self.assertEqual(summary["deleted_items"], 1)
            self.assertEqual(summary["deleted_messages"], 1)
            self.assertIsNone(db.get(1))
        finally:
            await rm.stop_serve_http()
            db.close()


if __name__ == "__main__":
    unittest.main()
