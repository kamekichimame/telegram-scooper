import logging
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from config import (
    CHAT_ID,
    RETRY_GIVEUP_DURATION,
    RETRY_INTERVAL_DURATION,
    STATE_PATH_DIR,
    STATE_RETENTION_DURATION,
)

logger = logging.getLogger("downloader")

SCHEMA_VERSION = 3

# messages.status
STATUS_PENDING = "pending"
STATUS_DONE = "done"
STATUS_FAILED = "failed"
STATUS_IGNORED = "ignored"

# media_items.status ("skipped" is never stored, it only marks an already completed item)
ITEM_DOWNLOADED = "downloaded"
ITEM_SUCCESS = "success"
ITEM_FAILED = "failed"
ITEM_SKIPPED = "skipped"

# media_items.storage_type
STORAGE_LOCAL = "local"
STORAGE_RCLONE = "rclone"

_SCHEMA_V3 = """
CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL);

-- One row per message of the destination chat (= the unit deleted on success)
CREATE TABLE IF NOT EXISTS messages (
    chat_id                TEXT    NOT NULL,
    message_id             INTEGER NOT NULL,
    message_date           TEXT    NOT NULL,
    kind                   TEXT    NOT NULL,
    grouped_id             INTEGER,
    text                   TEXT,
    text_entities          TEXT,
    forward_from           TEXT,
    source_link            TEXT,
    status                 TEXT    NOT NULL,
    attempts               INTEGER NOT NULL DEFAULT 0,
    first_seen_at          TEXT    NOT NULL,
    last_attempt_at        TEXT,
    first_failed_at        TEXT,
    last_error             TEXT,
    notified_first_failure INTEGER NOT NULL DEFAULT 0,
    notified_final_failure INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chat_id, message_id)
);

CREATE INDEX IF NOT EXISTS idx_messages_status_date ON messages(status, message_date);
CREATE INDEX IF NOT EXISTS idx_messages_grouped_id ON messages(chat_id, grouped_id);

-- Individual media of a message (a URL message expands into several rows)
CREATE TABLE IF NOT EXISTS media_items (
    chat_id           TEXT    NOT NULL,
    message_id        INTEGER NOT NULL,
    source_message_id INTEGER NOT NULL,
    source_chat       TEXT,
    source_text       TEXT,
    source_entities   TEXT,
    mime_type         TEXT,
    storage_type      TEXT    NOT NULL DEFAULT 'local',
    remote_path       TEXT,
    status            TEXT    NOT NULL,
    file_name         TEXT,
    file_size         INTEGER,
    error             TEXT,
    updated_at        TEXT    NOT NULL,
    PRIMARY KEY (chat_id, message_id, source_message_id),
    FOREIGN KEY (chat_id, message_id) REFERENCES messages(chat_id, message_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_media_items_file_name ON media_items(file_name);
CREATE INDEX IF NOT EXISTS idx_media_items_storage_status ON media_items(storage_type, status);
"""


def utcnow():
    return datetime.now(timezone.utc)


def to_iso(value):
    """datetime -> UTC ISO8601 string (comparable as text)."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def from_iso(value):
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


class Database:
    """Keeps track of what has been downloaded, uploaded, what failed and what to retry."""

    def __init__(self, chat_id=CHAT_ID, state_dir=STATE_PATH_DIR):
        self.chat_id = str(chat_id)
        self.path = Path(state_dir) / 'state.db'
        self.conn = None
        self._change_seq = 0

    def _bump_revision(self):
        self._change_seq += 1

    def get_revision(self):
        """Lightweight revision token that changes on both in-process and external DB writes."""
        if self.conn is None:
            return f"0:{self._change_seq}"
        row = self.conn.execute("PRAGMA data_version").fetchone()
        data_version = row[0] if row else 0
        return f"{data_version}:{self._change_seq}"

    # --- lifecycle ----------------------------------------------------
    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.conn = self._open()
        except sqlite3.DatabaseError as e:
            logger.error(f"State DB is unusable ({e}), starting from an empty one")
            self._quarantine()
            self.conn = self._open()
        logger.info(f"State DB ready: {self.path}")

    def _open(self):
        conn = sqlite3.connect(str(self.path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        self._migrate(conn)
        return conn

    def _quarantine(self):
        suffix = f".corrupt-{int(time.time())}"
        for path in (self.path, Path(f"{self.path}-wal"), Path(f"{self.path}-shm")):
            if path.exists():
                path.rename(Path(f"{path}{suffix}"))
                logger.error(f"Moved broken state file to {path}{suffix}")

    def _existing_columns(self, conn, table_name):
        rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
        return {row["name"] for row in rows}

    def _ensure_column(self, conn, table_name, col_name, col_def):
        if col_name not in self._existing_columns(conn, table_name):
            conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}")

    def _migrate(self, conn):
        version = 0
        try:
            row = conn.execute("SELECT version FROM schema_version").fetchone()
            if row:
                version = row["version"]
        except sqlite3.OperationalError:
            pass  # first run: schema_version does not exist yet

        if version == 0:
            conn.executescript(_SCHEMA_V3)
        elif version < SCHEMA_VERSION:
            if version < 2:
                self._ensure_column(conn, "messages", "forward_from", "TEXT")
                self._ensure_column(conn, "messages", "source_link", "TEXT")
                self._ensure_column(conn, "media_items", "source_text", "TEXT")
                self._ensure_column(conn, "media_items", "mime_type", "TEXT")
                self._ensure_column(
                    conn, "media_items", "storage_type", "TEXT NOT NULL DEFAULT 'local'"
                )
                self._ensure_column(conn, "media_items", "remote_path", "TEXT")
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_messages_grouped_id ON messages(chat_id, grouped_id)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_media_items_file_name ON media_items(file_name)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_media_items_storage_status "
                    "ON media_items(storage_type, status)"
                )
            if version < 3:
                self._ensure_column(conn, "messages", "text_entities", "TEXT")
                self._ensure_column(conn, "media_items", "source_entities", "TEXT")

        if version < SCHEMA_VERSION:
            conn.execute("DELETE FROM schema_version")
            conn.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
            conn.commit()
            logger.info(f"State DB schema migrated: v{version} -> v{SCHEMA_VERSION}")

    def close(self):
        if self.conn:
            self.conn.close()
            self.conn = None

    # --- reads --------------------------------------------------------
    def get(self, message_id):
        return self.conn.execute(
            "SELECT * FROM messages WHERE chat_id = ? AND message_id = ?",
            (self.chat_id, message_id),
        ).fetchone()

    def is_processed(self, message_id):
        """True when the message needs no further work (done / given up / ignored)."""
        row = self.get(message_id)
        return row is not None and row["status"] in (STATUS_DONE, STATUS_FAILED, STATUS_IGNORED)

    def should_retry(self, message_id, now=None):
        row = self.get(message_id)
        if row is None:
            return True  # never seen before
        if row["status"] in (STATUS_DONE, STATUS_FAILED, STATUS_IGNORED):
            return False
        last_attempt = from_iso(row["last_attempt_at"])
        if last_attempt is None:
            return True
        return (now or utcnow()) - last_attempt >= timedelta(minutes=RETRY_INTERVAL_DURATION)

    def is_expired(self, message_id, now=None):
        """True when the retry period has elapsed and the message is still pending."""
        row = self.get(message_id)
        if row is None or row["status"] != STATUS_PENDING:
            return False
        first_seen = from_iso(row["first_seen_at"])
        if first_seen is None:
            return False
        return (now or utcnow()) - first_seen > timedelta(minutes=RETRY_GIVEUP_DURATION)

    def completed_items(self, message_ids):
        """{(message_id, source_message_id): file_name} for media already saved."""
        result = {}
        for message_id in set(message_ids):
            rows = self.conn.execute(
                "SELECT source_message_id, file_name FROM media_items "
                "WHERE chat_id = ? AND message_id = ? AND status = ?",
                (self.chat_id, message_id, ITEM_SUCCESS),
            ).fetchall()
            for row in rows:
                result[(message_id, row["source_message_id"])] = row["file_name"]
        return result

    def downloaded_items(self, message_ids):
        """{(message_id, source_message_id): dict} for media downloaded to staging but not yet uploaded."""
        result = {}
        for message_id in set(message_ids):
            rows = self.conn.execute(
                "SELECT source_message_id, file_name, file_size, mime_type, source_text, source_chat "
                "FROM media_items "
                "WHERE chat_id = ? AND message_id = ? AND status = ?",
                (self.chat_id, message_id, ITEM_DOWNLOADED),
            ).fetchall()
            for row in rows:
                result[(message_id, row["source_message_id"])] = dict(row)
        return result

    def item_filenames(self, message_id):
        """All known file_name values for a message (used to clean up staging/part files on give-up)."""
        rows = self.conn.execute(
            "SELECT file_name FROM media_items WHERE chat_id = ? AND message_id = ? AND file_name IS NOT NULL",
            (self.chat_id, message_id),
        ).fetchall()
        return [row["file_name"] for row in rows]

    def failed_errors(self, message_id):
        rows = self.conn.execute(
            "SELECT source_message_id, error FROM media_items "
            "WHERE chat_id = ? AND message_id = ? AND status IN (?, ?) ORDER BY source_message_id",
            (self.chat_id, message_id, ITEM_FAILED, ITEM_DOWNLOADED),
        ).fetchall()
        errors = [row["error"] or f"message {row['source_message_id']}" for row in rows]
        if errors:
            return errors
        row = self.get(message_id)
        return [row["last_error"]] if row and row["last_error"] else [f"message {message_id}"]

    def was_notified(self, message_id, column):
        row = self.get(message_id)
        return bool(row and row[column])

    # --- writes -------------------------------------------------------
    def upsert_seen(
        self, message, kind, forward_from=None, source_link=None, text_entities=None, now=None
    ):
        """Registers the message as pending on first sight, keeping first_seen_at intact."""
        self.conn.execute(
            "INSERT INTO messages (chat_id, message_id, message_date, kind, grouped_id, text, "
            "text_entities, forward_from, source_link, status, first_seen_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(chat_id, message_id) DO UPDATE SET kind = excluded.kind, "
            "grouped_id = excluded.grouped_id, text = excluded.text, "
            "text_entities = COALESCE(excluded.text_entities, messages.text_entities), "
            "forward_from = COALESCE(excluded.forward_from, messages.forward_from), "
            "source_link = COALESCE(excluded.source_link, messages.source_link)",
            (
                self.chat_id,
                message.id,
                to_iso(message.date),
                kind,
                getattr(message, 'grouped_id', None),
                getattr(message, 'message', None) or None,
                text_entities,
                forward_from,
                source_link,
                STATUS_PENDING,
                to_iso(now or utcnow()),
            ),
        )
        self.conn.commit()
        self._bump_revision()

    def update_message_meta(self, message_id, forward_from=None, source_link=None):
        if forward_from is None and source_link is None:
            return
        self.conn.execute(
            "UPDATE messages SET "
            "forward_from = COALESCE(?, forward_from), "
            "source_link = COALESCE(?, source_link) "
            "WHERE chat_id = ? AND message_id = ?",
            (forward_from, source_link, self.chat_id, message_id),
        )
        self.conn.commit()
        self._bump_revision()

    def mark_status(self, message_id, status):
        self.conn.execute(
            "UPDATE messages SET status = ? WHERE chat_id = ? AND message_id = ?",
            (status, self.chat_id, message_id),
        )
        self.conn.commit()
        self._bump_revision()

    def mark_notified(self, message_id, column):
        if column not in ("notified_first_failure", "notified_final_failure"):
            raise ValueError(f"Unknown notification column: {column}")
        self.conn.execute(
            f"UPDATE messages SET {column} = 1 WHERE chat_id = ? AND message_id = ?",
            (self.chat_id, message_id),
        )
        self.conn.commit()

    def record_attempt(self, message_id, items, success, error=None, now=None):
        """Stores the per-item results of one attempt and updates the message row."""
        now_iso = to_iso(now or utcnow())
        errors = [
            item["error"] for item in items
            if item["status"] in (ITEM_FAILED, ITEM_DOWNLOADED) and item.get("error")
        ]
        if error:
            errors.append(error)
        last_error = "\n".join(errors)[:2000] or None
        status = STATUS_DONE if success else STATUS_PENDING

        with self.conn:
            for item in items:
                if item["status"] == ITEM_SKIPPED:
                    continue  # already stored by a previous attempt
                self.conn.execute(
                    "INSERT INTO media_items (chat_id, message_id, source_message_id, source_chat, "
                    "source_text, source_entities, mime_type, storage_type, remote_path, "
                    "status, file_name, file_size, error, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(chat_id, message_id, source_message_id) DO UPDATE SET "
                    "source_chat = COALESCE(excluded.source_chat, media_items.source_chat), "
                    "source_text = COALESCE(excluded.source_text, media_items.source_text), "
                    "source_entities = COALESCE(excluded.source_entities, media_items.source_entities), "
                    "mime_type = COALESCE(excluded.mime_type, media_items.mime_type), "
                    "storage_type = excluded.storage_type, "
                    "remote_path = COALESCE(excluded.remote_path, media_items.remote_path), "
                    "status = excluded.status, "
                    "file_name = COALESCE(excluded.file_name, media_items.file_name), "
                    "file_size = COALESCE(excluded.file_size, media_items.file_size), "
                    "error = excluded.error, "
                    "updated_at = excluded.updated_at "
                    "WHERE excluded.status = 'success' OR media_items.status <> 'success'",
                    (
                        self.chat_id,
                        message_id,
                        item["source_message_id"],
                        item.get("source_chat"),
                        item.get("source_text"),
                        item.get("source_entities"),
                        item.get("mime_type"),
                        item.get("storage_type") or STORAGE_LOCAL,
                        item.get("remote_path"),
                        item["status"],
                        item.get("file_name"),
                        item.get("file_size"),
                        item.get("error"),
                        now_iso,
                    ),
                )
            self.conn.execute(
                "UPDATE messages SET status = ?, attempts = attempts + 1, last_attempt_at = ?, "
                "last_error = ?, first_failed_at = CASE WHEN ? IS NULL THEN first_failed_at "
                "ELSE COALESCE(first_failed_at, ?) END "
                "WHERE chat_id = ? AND message_id = ?",
                (status, now_iso, last_error, last_error, now_iso, self.chat_id, message_id),
            )
        self._bump_revision()

    def request_retry(self, message_id, now=None):
        """Resets a failed/pending message so it can be retried immediately."""
        now_iso = to_iso(now or utcnow())
        with self.conn:
            cursor = self.conn.execute(
                "UPDATE messages SET status = ?, last_attempt_at = NULL, "
                "first_seen_at = ?, notified_final_failure = 0 "
                "WHERE chat_id = ? AND message_id = ? AND status IN (?, ?)",
                (STATUS_PENDING, now_iso, self.chat_id, message_id, STATUS_FAILED, STATUS_PENDING),
            )
        if cursor.rowcount > 0:
            self._bump_revision()
        return cursor.rowcount > 0

    def prune(self, now=None):
        """Drops rows older than the retention period (0 = keep forever)."""
        if STATE_RETENTION_DURATION <= 0:
            return 0
        cutoff = to_iso((now or utcnow()) - timedelta(minutes=STATE_RETENTION_DURATION))
        with self.conn:
            cursor = self.conn.execute(
                "DELETE FROM messages WHERE chat_id = ? AND message_date < ?",
                (self.chat_id, cutoff),
            )
        if cursor.rowcount:
            self._bump_revision()
            logger.info(f"Pruned {cursor.rowcount} state row(s) older than {cutoff}")
        return cursor.rowcount

    # --- WebUI & remote sync queries ----------------------------------
    def get_media_item(self, message_id, source_message_id):
        row = self.conn.execute(
            "SELECT * FROM media_items WHERE chat_id = ? AND message_id = ? AND source_message_id = ?",
            (self.chat_id, message_id, source_message_id),
        ).fetchone()
        return dict(row) if row else None

    def delete_media_item(self, message_id, source_message_id):
        """
        Deletes a media_items row. If the parent message has no remaining media_items,
        deletes the parent message row as well.
        Returns (deleted_item_dict or None, parent_deleted_bool).
        """
        existing = self.get_media_item(message_id, source_message_id)
        if not existing:
            return None, False

        parent_deleted = False
        with self.conn:
            self.conn.execute(
                "DELETE FROM media_items WHERE chat_id = ? AND message_id = ? AND source_message_id = ?",
                (self.chat_id, message_id, source_message_id),
            )
            remaining = self.conn.execute(
                "SELECT COUNT(*) AS cnt FROM media_items WHERE chat_id = ? AND message_id = ?",
                (self.chat_id, message_id),
            ).fetchone()["cnt"]
            if remaining == 0:
                cur = self.conn.execute(
                    "DELETE FROM messages WHERE chat_id = ? AND message_id = ?",
                    (self.chat_id, message_id),
                )
                parent_deleted = cur.rowcount > 0
        self._bump_revision()
        return existing, parent_deleted

    def list_synced_media_items(self, storage_type, older_than_iso):
        """
        Returns completed media_items of completed messages older than older_than_iso,
        eligible for remote/local existence reconciliation.
        """
        rows = self.conn.execute(
            "SELECT mi.message_id, mi.source_message_id, mi.file_name, mi.remote_path, "
            "mi.storage_type, mi.updated_at "
            "FROM media_items mi "
            "JOIN messages m ON m.chat_id = mi.chat_id AND m.message_id = mi.message_id "
            "WHERE mi.chat_id = ? AND m.status = ? AND mi.status = ? "
            "AND mi.storage_type = ? AND mi.updated_at < ?",
            (self.chat_id, STATUS_DONE, ITEM_SUCCESS, storage_type, older_than_iso),
        ).fetchall()
        return [dict(r) for r in rows]

    def prune_missing_media_items(self, keys):
        """
        Removes media_items for [(message_id, source_message_id), ...] and deletes any
        parent messages that no longer have any media_items.
        Returns (deleted_items_count, deleted_messages_count).
        """
        if not keys:
            return 0, 0
        deleted_items = 0
        affected_msg_ids = set()
        with self.conn:
            for message_id, source_message_id in keys:
                cur = self.conn.execute(
                    "DELETE FROM media_items WHERE chat_id = ? AND message_id = ? AND source_message_id = ?",
                    (self.chat_id, message_id, source_message_id),
                )
                if cur.rowcount:
                    deleted_items += cur.rowcount
                    affected_msg_ids.add(message_id)

            deleted_messages = 0
            for message_id in affected_msg_ids:
                remaining = self.conn.execute(
                    "SELECT COUNT(*) AS cnt FROM media_items WHERE chat_id = ? AND message_id = ?",
                    (self.chat_id, message_id),
                ).fetchone()["cnt"]
                if remaining == 0:
                    cur = self.conn.execute(
                        "DELETE FROM messages WHERE chat_id = ? AND message_id = ?",
                        (self.chat_id, message_id),
                    )
                    deleted_messages += cur.rowcount
        if deleted_items > 0 or deleted_messages > 0:
            self._bump_revision()
        return deleted_items, deleted_messages

    def list_messages(
        self,
        *,
        limit=50,
        before_id=None,
        status=None,
        query=None,
        forward_from=None,
        storage_type=None,
        order="desc",
    ):
        """Returns messages with nested media_items for the Telegram-style WebUI."""
        conditions = ["m.chat_id = ?", "m.kind <> 'text'"]
        params = [self.chat_id]

        if before_id is not None:
            if order == "asc":
                conditions.append("m.message_id > ?")
            else:
                conditions.append("m.message_id < ?")
            params.append(before_id)

        if status and status != "all":
            conditions.append("m.status = ?")
            params.append(status)

        if forward_from:
            conditions.append("m.forward_from = ?")
            params.append(forward_from)

        if storage_type and storage_type != "all":
            conditions.append(
                "EXISTS (SELECT 1 FROM media_items mi WHERE mi.chat_id = m.chat_id "
                "AND mi.message_id = m.message_id AND mi.storage_type = ?)"
            )
            params.append(storage_type)

        if query:
            q = f"%{query.strip()}%"
            conditions.append(
                "("
                "COALESCE(m.text, '') LIKE ? OR "
                "COALESCE(m.forward_from, '') LIKE ? OR "
                "COALESCE(m.source_link, '') LIKE ? OR "
                "CAST(m.message_id AS TEXT) LIKE ? OR "
                "EXISTS (SELECT 1 FROM media_items mi WHERE mi.chat_id = m.chat_id "
                "AND mi.message_id = m.message_id AND ("
                "COALESCE(mi.file_name, '') LIKE ? OR "
                "COALESCE(mi.source_text, '') LIKE ? OR "
                "COALESCE(mi.remote_path, '') LIKE ?"
                "))"
                ")"
            )
            params.extend([q, q, q, q, q, q, q])

        where_sql = " AND ".join(conditions)
        direction = "ASC" if order == "asc" else "DESC"
        params.append(max(1, min(int(limit), 200)))

        msg_rows = self.conn.execute(
            f"SELECT m.* FROM messages m WHERE {where_sql} "
            f"ORDER BY m.message_id {direction} LIMIT ?",
            params,
        ).fetchall()

        messages = [dict(r) for r in msg_rows]
        if not messages:
            return []

        msg_ids = [m["message_id"] for m in messages]
        placeholders = ",".join("?" for _ in msg_ids)
        item_rows = self.conn.execute(
            f"SELECT * FROM media_items WHERE chat_id = ? AND message_id IN ({placeholders}) "
            "ORDER BY source_message_id ASC",
            [self.chat_id, *msg_ids],
        ).fetchall()

        by_msg = {}
        for r in item_rows:
            by_msg.setdefault(r["message_id"], []).append(dict(r))

        for m in messages:
            m["media_items"] = by_msg.get(m["message_id"], [])

        return messages

    def get_stats(self):
        status_rows = self.conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM messages WHERE chat_id = ? AND kind <> 'text' "
            "GROUP BY status",
            (self.chat_id,),
        ).fetchall()
        status_counts = {r["status"]: r["cnt"] for r in status_rows}

        storage_rows = self.conn.execute(
            "SELECT storage_type, COUNT(*) AS cnt, COALESCE(SUM(file_size), 0) AS total_bytes "
            "FROM media_items WHERE chat_id = ? AND status = ? GROUP BY storage_type",
            (self.chat_id, ITEM_SUCCESS),
        ).fetchall()
        storage = {
            r["storage_type"]: {"count": r["cnt"], "bytes": r["total_bytes"]}
            for r in storage_rows
        }

        sender_rows = self.conn.execute(
            "SELECT forward_from, COUNT(*) AS cnt FROM messages "
            "WHERE chat_id = ? AND kind <> 'text' AND forward_from IS NOT NULL AND forward_from <> '' "
            "GROUP BY forward_from ORDER BY cnt DESC LIMIT 100",
            (self.chat_id,),
        ).fetchall()
        senders = [{"name": r["forward_from"], "count": r["cnt"]} for r in sender_rows]

        total_messages = sum(status_counts.values())
        total_media = sum(v["count"] for v in storage.values())
        total_bytes = sum(v["bytes"] for v in storage.values())

        return {
            "total_messages": total_messages,
            "status_counts": {
                STATUS_DONE: status_counts.get(STATUS_DONE, 0),
                STATUS_PENDING: status_counts.get(STATUS_PENDING, 0),
                STATUS_FAILED: status_counts.get(STATUS_FAILED, 0),
            },
            "total_media": total_media,
            "total_bytes": total_bytes,
            "storage": storage,
            "senders": senders,
        }
