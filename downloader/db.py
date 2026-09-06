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

SCHEMA_VERSION = 1

# messages.status
STATUS_PENDING = "pending"
STATUS_DONE = "done"
STATUS_FAILED = "failed"
STATUS_IGNORED = "ignored"

# media_items.status ("skipped" is never stored, it only marks an already downloaded item)
ITEM_SUCCESS = "success"
ITEM_FAILED = "failed"
ITEM_SKIPPED = "skipped"

_SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL);

-- One row per message of the destination chat (= the unit deleted on success)
CREATE TABLE IF NOT EXISTS messages (
    chat_id                TEXT    NOT NULL,
    message_id             INTEGER NOT NULL,
    message_date           TEXT    NOT NULL,
    kind                   TEXT    NOT NULL,
    grouped_id             INTEGER,
    text                   TEXT,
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

-- Individual media of a message (a URL message expands into several rows)
CREATE TABLE IF NOT EXISTS media_items (
    chat_id           TEXT    NOT NULL,
    message_id        INTEGER NOT NULL,
    source_message_id INTEGER NOT NULL,
    source_chat       TEXT,
    status            TEXT    NOT NULL,
    file_name         TEXT,
    file_size         INTEGER,
    error             TEXT,
    updated_at        TEXT    NOT NULL,
    PRIMARY KEY (chat_id, message_id, source_message_id),
    FOREIGN KEY (chat_id, message_id) REFERENCES messages(chat_id, message_id) ON DELETE CASCADE
);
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
    """Keeps track of what has been downloaded, what failed and what to retry."""

    def __init__(self, chat_id=CHAT_ID, state_dir=STATE_PATH_DIR):
        self.chat_id = str(chat_id)
        self.path = Path(state_dir) / 'state.db'
        self.conn = None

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
        conn = sqlite3.connect(str(self.path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        self._migrate(conn)
        return conn

    def _quarantine(self):
        suffix = f".corrupt-{int(time.time())}"
        for path in (self.path, Path(f"{self.path}-wal"), Path(f"{self.path}-shm")):
            if path.exists():
                path.rename(Path(f"{path}{suffix}"))
                logger.error(f"Moved broken state file to {path}{suffix}")

    def _migrate(self, conn):
        version = 0
        try:
            row = conn.execute("SELECT version FROM schema_version").fetchone()
            if row:
                version = row["version"]
        except sqlite3.OperationalError:
            pass  # first run: schema_version does not exist yet
        if version < SCHEMA_VERSION:
            conn.executescript(_SCHEMA_V1)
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
        """{(message_id, source_message_id): file_name} for media already downloaded."""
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

    def failed_errors(self, message_id):
        rows = self.conn.execute(
            "SELECT source_message_id, error FROM media_items "
            "WHERE chat_id = ? AND message_id = ? AND status = ? ORDER BY source_message_id",
            (self.chat_id, message_id, ITEM_FAILED),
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
    def upsert_seen(self, message, kind, now=None):
        """Registers the message as pending on first sight, keeping first_seen_at intact."""
        self.conn.execute(
            "INSERT INTO messages (chat_id, message_id, message_date, kind, grouped_id, text, "
            "status, first_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(chat_id, message_id) DO UPDATE SET kind = excluded.kind, "
            "grouped_id = excluded.grouped_id, text = excluded.text",
            (
                self.chat_id,
                message.id,
                to_iso(message.date),
                kind,
                getattr(message, 'grouped_id', None),
                getattr(message, 'message', None) or None,
                STATUS_PENDING,
                to_iso(now or utcnow()),
            ),
        )
        self.conn.commit()

    def mark_status(self, message_id, status):
        self.conn.execute(
            "UPDATE messages SET status = ? WHERE chat_id = ? AND message_id = ?",
            (status, self.chat_id, message_id),
        )
        self.conn.commit()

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
        errors = [item["error"] for item in items
                  if item["status"] == ITEM_FAILED and item.get("error")]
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
                    "status, file_name, file_size, error, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(chat_id, message_id, source_message_id) DO UPDATE SET "
                    "source_chat = excluded.source_chat, status = excluded.status, "
                    "file_name = excluded.file_name, file_size = excluded.file_size, "
                    "error = excluded.error, updated_at = excluded.updated_at "
                    "WHERE excluded.status = 'success' OR media_items.status <> 'success'",
                    (
                        self.chat_id,
                        message_id,
                        item["source_message_id"],
                        item.get("source_chat"),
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
            logger.info(f"Pruned {cursor.rowcount} state row(s) older than {cutoff}")
        return cursor.rowcount
