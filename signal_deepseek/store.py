"""SQLite persistence for deduplication and short DeepSeek chat histories."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any


class Store:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(str(path), timeout=15)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("PRAGMA synchronous=NORMAL")
        self._init_schema()

    def _init_schema(self) -> None:
        self._connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
                content TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_history_conversation
                ON history(conversation_id, id);
            CREATE TABLE IF NOT EXISTS processed_messages (
                dedupe_key TEXT PRIMARY KEY,
                processed_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        self._connection.commit()

    def close(self) -> None:
        self._connection.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def recent_history(self, conversation_id: str, limit: int) -> list[dict[str, str]]:
        if limit <= 0:
            return []
        rows = self._connection.execute(
            """
            SELECT role, content FROM history
            WHERE conversation_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (conversation_id, limit),
        ).fetchall()
        return [{"role": row["role"], "content": row["content"]} for row in reversed(rows)]

    def append_turn(self, conversation_id: str, user_text: str, assistant_text: str) -> None:
        now = time.time()
        with self._connection:
            self._connection.executemany(
                """
                INSERT INTO history(conversation_id, role, content, created_at)
                VALUES (?, ?, ?, ?)
                """,
                [
                    (conversation_id, "user", user_text, now),
                    (conversation_id, "assistant", assistant_text, now),
                ],
            )

    def is_processed(self, dedupe_key: str) -> bool:
        row = self._connection.execute(
            "SELECT 1 FROM processed_messages WHERE dedupe_key = ?", (dedupe_key,)
        ).fetchone()
        return row is not None

    def mark_processed(self, dedupe_key: str) -> None:
        with self._connection:
            self._connection.execute(
                "INSERT OR IGNORE INTO processed_messages(dedupe_key, processed_at) VALUES (?, ?)",
                (dedupe_key, time.time()),
            )

    def count_history(self, conversation_id: str | None = None) -> int:
        if conversation_id is None:
            row = self._connection.execute("SELECT COUNT(*) AS count FROM history").fetchone()
        else:
            row = self._connection.execute(
                "SELECT COUNT(*) AS count FROM history WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
        return int(row["count"])

    def processed_count(self) -> int:
        row = self._connection.execute("SELECT COUNT(*) AS count FROM processed_messages").fetchone()
        return int(row["count"])

    def get_meta(self, key: str) -> str | None:
        row = self._connection.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row is not None else None

    def set_meta(self, key: str, value: str) -> None:
        with self._connection:
            self._connection.execute(
                """
                INSERT INTO meta(key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )

    def schema_version(self) -> int:
        row: Any = self._connection.execute("PRAGMA user_version").fetchone()
        return int(row[0])
