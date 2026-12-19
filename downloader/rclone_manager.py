import asyncio
import logging
import os
import re
from datetime import timedelta
from urllib.parse import quote

from config import (
    DOWNLOAD_DIR,
    RCLONE_CONFIG,
    RCLONE_EXTRA_ARGS,
    RCLONE_REMOTE,
    RCLONE_SERVE_PORT,
    RCLONE_TRANSFERS,
    REMOTE_SYNC_GRACE_DURATION,
    REMOTE_SYNC_INTERVAL_DURATION,
    REMOTE_SYNC_SAFETY_THRESHOLD,
)
from db import STORAGE_LOCAL, STORAGE_RCLONE, to_iso, utcnow
from progress import cleanup_progress, progress_hook

logger = logging.getLogger("downloader")

_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)%")


class RcloneManager:
    """Manages rclone moveto uploads, remote file listing/deletion, and internal serve http."""

    def __init__(
        self,
        remote=None,
        config_path=None,
        transfers=None,
        extra_args=None,
        serve_port=None,
    ):
        self.remote = (RCLONE_REMOTE if remote is None else remote).strip().rstrip("/")
        self.config_path = RCLONE_CONFIG if config_path is None else config_path
        self.transfers = RCLONE_TRANSFERS if transfers is None else transfers
        self.extra_args = list(RCLONE_EXTRA_ARGS if extra_args is None else extra_args)
        self.serve_port = RCLONE_SERVE_PORT if serve_port is None else serve_port
        self._semaphore = None
        self._serve_proc = None

    @property
    def enabled(self):
        return bool(self.remote)

    def _get_semaphore(self):
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(max(1, self.transfers))
        return self._semaphore

    def _base_cmd(self):
        cmd = ["rclone"]
        if self.config_path and os.path.isfile(self.config_path):
            cmd.extend(["--config", self.config_path])
        if self.extra_args:
            cmd.extend(self.extra_args)
        return cmd

    def remote_target(self, rel_path):
        rel = rel_path.lstrip("/")
        if self.remote.endswith(":"):
            return f"{self.remote}{rel}"
        return f"{self.remote}/{rel}"

    def serve_url(self, rel_path):
        rel = quote(rel_path.lstrip("/"), safe="/")
        return f"http://127.0.0.1:{self.serve_port}/{rel}"

    async def upload_file(self, local_path, remote_rel_path, progress_key=None, message_id=None):
        """Moves a staged local file to the configured rclone remote (supports crypt)."""
        if not self.enabled:
            raise RuntimeError("RCLONE_REMOTE is not configured")
        if not os.path.isfile(local_path):
            raise FileNotFoundError(f"Staged file not found: {local_path}")

        file_size = os.path.getsize(local_path)
        target = self.remote_target(remote_rel_path)
        key = progress_key or os.path.basename(local_path)

        async with self._get_semaphore():
            await progress_hook(0, file_size, key, stage="uploading", message_id=message_id)
            cmd = [
                *self._base_cmd(),
                "moveto",
                local_path,
                target,
                "--stats", "2s",
                "--stats-one-line",
                "-v",
            ]
            logger.info(f"Uploading via rclone: {os.path.basename(local_path)} -> {target}")
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )

            stderr_lines = []
            assert proc.stderr is not None
            while True:
                line = await proc.stderr.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").strip()
                if text:
                    stderr_lines.append(text)
                    m = _PERCENT_RE.search(text)
                    if m and file_size > 0:
                        pct = min(99.0, float(m.group(1)))
                        await progress_hook(
                            int(file_size * pct / 100.0),
                            file_size,
                            key,
                            stage="uploading",
                            message_id=message_id,
                        )

            await proc.wait()
            if proc.returncode != 0:
                cleanup_progress(key)
                err_tail = " | ".join(stderr_lines[-5:]) if stderr_lines else f"exit code {proc.returncode}"
                raise RuntimeError(f"rclone moveto failed: {err_tail}")

            await progress_hook(file_size, file_size, key, stage="uploading", message_id=message_id)
            return remote_rel_path.lstrip("/")

    async def list_remote_files(self):
        """Returns a set of relative file paths currently stored on the rclone remote."""
        if not self.enabled:
            return set()

        cmd = [*self._base_cmd(), "lsf", "-R", "--files-only", self.remote]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        if proc.returncode != 0:
            err = stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"rclone lsf failed (code {proc.returncode}): {err}")

        files = set()
        for line in stdout.decode("utf-8", errors="replace").splitlines():
            cleaned = line.strip().lstrip("/")
            if cleaned:
                files.add(cleaned)
        return files

    async def delete_remote_file(self, remote_rel_path):
        """Deletes a single file from the rclone remote. Returns True if deleted, False if already missing."""
        if not self.enabled:
            return False

        target = self.remote_target(remote_rel_path)
        cmd = [*self._base_cmd(), "deletefile", target]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0:
            err = stderr.decode("utf-8", errors="replace").strip()
            if "not found" in err.lower() or "object not found" in err.lower():
                return False
            raise RuntimeError(f"rclone deletefile failed (code {proc.returncode}): {err}")
        return True

    async def start_serve_http(self):
        """Starts internal loopback `rclone serve http` for transparent crypt decryption + Range streaming."""
        if not self.enabled:
            return
        if self._serve_proc and self._serve_proc.returncode is None:
            return

        cmd = [
            *self._base_cmd(),
            "serve",
            "http",
            self.remote,
            "--addr",
            f"127.0.0.1:{self.serve_port}",
            "--read-only",
        ]
        try:
            self._serve_proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            logger.info(
                f"Started internal rclone serve http on 127.0.0.1:{self.serve_port} for {self.remote}"
            )
        except FileNotFoundError:
            logger.error("rclone binary not found; cannot start rclone serve http")
            self._serve_proc = None

    async def stop_serve_http(self):
        if not self._serve_proc:
            return
        if self._serve_proc.returncode is None:
            self._serve_proc.terminate()
            try:
                await asyncio.wait_for(self._serve_proc.wait(), timeout=5)
            except asyncio.TimeoutError:
                self._serve_proc.kill()
                await self._serve_proc.wait()
        self._serve_proc = None


def _list_local_files(download_dir):
    if not download_dir or not os.path.isdir(download_dir):
        return set()
    files = set()
    for root, _, filenames in os.walk(download_dir):
        for fname in filenames:
            if fname.endswith(".part"):
                continue
            rel = os.path.relpath(os.path.join(root, fname), download_dir)
            files.add(rel.replace("\\", "/").lstrip("/"))
    return files


async def sync_storage_with_db(
    db,
    rclone_manager=None,
    download_dir=DOWNLOAD_DIR,
    force=False,
    now=None,
):
    """
    Reconciles DB entries (done/success) against actual files in rclone and local storage.
    Prunes DB rows whose backing files were deleted externally, with a safety threshold
    to guard against empty/misconfigured mounts.
    """
    current_time = now or utcnow()
    cutoff_iso = to_iso(current_time - timedelta(minutes=REMOTE_SYNC_GRACE_DURATION))

    summary = {
        "rclone": {"checked": 0, "missing": 0, "deleted_items": 0, "deleted_messages": 0, "aborted": False, "error": None},
        "local": {"checked": 0, "missing": 0, "deleted_items": 0, "deleted_messages": 0, "aborted": False, "error": None},
        "deleted_items": 0,
        "deleted_messages": 0,
        "safety_aborted": False,
    }

    async def _reconcile(storage_type, list_fn):
        bucket = summary[storage_type]
        candidates = db.list_synced_media_items(storage_type, cutoff_iso)
        bucket["checked"] = len(candidates)
        if not candidates:
            return

        try:
            existing = await list_fn()
        except Exception as e:
            logger.error(f"Storage sync ({storage_type}) failed to list files: {e}")
            bucket["error"] = str(e)
            return

        missing_keys = []
        for item in candidates:
            rel = (item.get("remote_path") or item.get("file_name") or "").lstrip("/")
            if not rel or rel not in existing:
                missing_keys.append((item["message_id"], item["source_message_id"]))

        bucket["missing"] = len(missing_keys)
        if not missing_keys:
            return

        ratio = len(missing_keys) / len(candidates)
        if not force and len(candidates) >= 5 and ratio >= REMOTE_SYNC_SAFETY_THRESHOLD:
            logger.warning(
                f"Storage sync ({storage_type}) aborted by safety valve: "
                f"{len(missing_keys)}/{len(candidates)} ({ratio:.0%}) files missing. "
                "Use WebUI Force Sync if this deletion was intentional."
            )
            bucket["aborted"] = True
            summary["safety_aborted"] = True
            return

        del_items, del_msgs = db.prune_missing_media_items(missing_keys)
        bucket["deleted_items"] = del_items
        bucket["deleted_messages"] = del_msgs
        summary["deleted_items"] += del_items
        summary["deleted_messages"] += del_msgs
        logger.info(
            f"Storage sync ({storage_type}) pruned {del_items} missing media item(s) "
            f"and {del_msgs} empty message(s)"
        )

    if rclone_manager and rclone_manager.enabled:
        await _reconcile(STORAGE_RCLONE, rclone_manager.list_remote_files)

    if download_dir and os.path.isdir(download_dir):
        async def _local_list():
            return _list_local_files(download_dir)
        await _reconcile(STORAGE_LOCAL, _local_list)

    return summary


async def remote_sync_loop(db, rclone_manager):
    """Periodically reconciles remote/local storage against state.db."""
    if REMOTE_SYNC_INTERVAL_DURATION <= 0:
        logger.info("Periodic storage sync is disabled (REMOTE_SYNC_INTERVAL_DURATION=0)")
        return

    logger.info(
        f"Periodic storage sync enabled: every {REMOTE_SYNC_INTERVAL_DURATION} min "
        f"(grace {REMOTE_SYNC_GRACE_DURATION} min)"
    )
    while True:
        await asyncio.sleep(REMOTE_SYNC_INTERVAL_DURATION * 60)
        try:
            await sync_storage_with_db(db, rclone_manager, force=False)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Periodic storage sync failed")
