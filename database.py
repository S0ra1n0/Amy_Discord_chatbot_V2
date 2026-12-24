import sqlite3

import config
from typing import Any, Dict, List, Optional, Tuple, Union

DEFAULT_MAX_MESSAGES: int = 10
MIN_MAX_MESSAGES: int = 2

MIGRATIONS: List[str] = [
    """
            CREATE TABLE IF NOT EXISTS messages (
                id        INTEGER PRIMARY KEY AUTOINCREMENT,
                server    TEXT NOT NULL,
                channel   TEXT NOT NULL,
                role      TEXT NOT NULL,
                content   TEXT NOT NULL,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS idx_server_channel ON messages(server, channel);

            CREATE TABLE IF NOT EXISTS bot_voice_channels (
                channel_id INTEGER PRIMARY KEY,
                guild_id   INTEGER NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS settings (
                key        TEXT PRIMARY KEY,
                value      TEXT NOT NULL,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );

            -- One row per queued track. slot 0 is whatever was playing, 1..n the queue in
            -- order, so restoring is just "read in slot order".
            CREATE TABLE IF NOT EXISTS saved_queue (
                guild_id     INTEGER NOT NULL,
                slot         INTEGER NOT NULL,
                title        TEXT    NOT NULL,
                query        TEXT    NOT NULL,
                duration     INTEGER,
                requested_by TEXT    NOT NULL DEFAULT 'unknown',
                is_local     INTEGER NOT NULL DEFAULT 0,
                thumbnail    TEXT,
                PRIMARY KEY (guild_id, slot)
            );

            CREATE TABLE IF NOT EXISTS saved_player (
                guild_id         INTEGER PRIMARY KEY,
                loop_mode        TEXT    NOT NULL DEFAULT 'off',
                volume           REAL    NOT NULL DEFAULT 1.0,
                voice_channel_id INTEGER,
                text_channel_id  INTEGER,
                resume_position  REAL    NOT NULL DEFAULT 0,
                saved_at         DATETIME DEFAULT CURRENT_TIMESTAMP
            );
""",
    """
            ALTER TABLE saved_queue ADD COLUMN requester_id INTEGER;
            ALTER TABLE saved_queue ADD COLUMN is_autoplay INTEGER NOT NULL DEFAULT 0;
""",
    """
            CREATE TABLE guild_settings (
                guild_id INTEGER NOT NULL,
                key      TEXT    NOT NULL,
                value    TEXT    NOT NULL,
                PRIMARY KEY (guild_id, key)
            );
""",
]
SCHEMA_VERSION: int = len(MIGRATIONS)


class SchemaTooNewError(RuntimeError):
    pass


def schema_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def apply_migrations(conn: sqlite3.Connection, migrations: List[str]) -> int:
    current = schema_version(conn)
    target = len(migrations)
    if current > target:
        raise SchemaTooNewError(
            f"This database is at schema version {current}, but this version of Amy only "
            f"understands up to {target}. It was written by a newer Amy - update the code, "
            f"or point AMY_DB_PATH at a different file."
        )
    for version in range(current, target):
        try:
            conn.executescript(
                "BEGIN;\n" + migrations[version]
                + f"\nPRAGMA user_version = {version + 1};\nCOMMIT;"
            )
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
    return target


class ConversationDB:
    def __init__(self, db_path: str = "amy_memory.db",
                 max_messages: int = DEFAULT_MAX_MESSAGES) -> None:
        self.path = db_path
        self.max_messages = max(MIN_MAX_MESSAGES, max_messages)
        self._flag_cache: Dict[Tuple[int, str, bool], bool] = {}
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        try:
            self._create_tables()
        except Exception:
            self.conn.close()
            raise

    def _create_tables(self) -> None:
        apply_migrations(self.conn, MIGRATIONS)

    def save_player_state(self, guild_id: int, tracks: List[Dict[str, Any]],
                          loop_mode: str, volume: float,
                          voice_channel_id: Optional[int],
                          text_channel_id: Optional[int],
                          resume_position: float = 0.0) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM saved_queue WHERE guild_id = ?", (guild_id,))
            self.conn.executemany("""
                INSERT INTO saved_queue
                    (guild_id, slot, title, query, duration, requested_by, is_local, thumbnail,
                     requester_id, is_autoplay)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, [(guild_id, i, t["title"], t["query"], t.get("duration"),
                   t.get("requested_by", "unknown"), 1 if t.get("is_local") else 0,
                   t.get("thumbnail"), t.get("requester_id"),
                   1 if t.get("is_autoplay") else 0)
                  for i, t in enumerate(tracks)])
            self.conn.execute("""
                INSERT INTO saved_player (guild_id, loop_mode, volume, voice_channel_id,
                                          text_channel_id, resume_position, saved_at)
                VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(guild_id) DO UPDATE SET
                    loop_mode = excluded.loop_mode,
                    volume = excluded.volume,
                    voice_channel_id = excluded.voice_channel_id,
                    text_channel_id = excluded.text_channel_id,
                    resume_position = excluded.resume_position,
                    saved_at = CURRENT_TIMESTAMP
            """, (guild_id, loop_mode, volume, voice_channel_id, text_channel_id,
                  resume_position))

    def load_player_state(self, guild_id: int) -> Optional[Dict[str, Any]]:
        row = self.conn.execute("""
            SELECT loop_mode, volume, voice_channel_id, text_channel_id, resume_position
            FROM saved_player WHERE guild_id = ?
        """, (guild_id,)).fetchone()
        if row is None:
            return None
        tracks = [
            {"title": r[0], "query": r[1], "duration": r[2], "requested_by": r[3],
             "is_local": bool(r[4]), "thumbnail": r[5],
             "requester_id": r[6], "is_autoplay": bool(r[7])}
            for r in self.conn.execute("""
                SELECT title, query, duration, requested_by, is_local, thumbnail,
                       requester_id, is_autoplay
                FROM saved_queue WHERE guild_id = ? ORDER BY slot ASC
            """, (guild_id,))
        ]
        return {
            "loop_mode": row[0],
            "volume": row[1],
            "voice_channel_id": row[2],
            "text_channel_id": row[3],
            "resume_position": row[4],
            "tracks": tracks,
        }

    def saved_guild_ids(self) -> List[int]:
        return [r[0] for r in self.conn.execute("SELECT guild_id FROM saved_player")]

    def clear_player_state(self, guild_id: int) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM saved_queue WHERE guild_id = ?", (guild_id,))
            self.conn.execute("DELETE FROM saved_player WHERE guild_id = ?", (guild_id,))

    def get_setting(self, key: str, default: Optional[str] = None) -> Optional[str]:
        row = self.conn.execute(
            "SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row[0] if row else default

    def set_setting(self, key: str, value: str) -> None:
        self.conn.execute("""
            INSERT INTO settings (key, value, updated_at)
            VALUES (?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value,
                                           updated_at = CURRENT_TIMESTAMP
        """, (key, value))
        self.conn.commit()
        self._forget_flags(key)

    def _forget_flags(self, key: str, guild_id: Optional[int] = None) -> None:
        for cached in [k for k in self._flag_cache
                       if k[1] == key and (guild_id is None or k[0] == guild_id)]:
            del self._flag_cache[cached]

    def get_guild_setting(self, guild_id: int, key: str) -> Optional[str]:
        row = self.conn.execute(
            "SELECT value FROM guild_settings WHERE guild_id = ? AND key = ?",
            (guild_id, key)).fetchone()
        return row[0] if row else None

    def set_guild_setting(self, guild_id: int, key: str, value: str) -> None:
        self.conn.execute("""
            INSERT INTO guild_settings (guild_id, key, value) VALUES (?, ?, ?)
            ON CONFLICT(guild_id, key) DO UPDATE SET value = excluded.value
        """, (guild_id, key, value))
        self.conn.commit()
        self._forget_flags(key, guild_id)

    def clear_guild_setting(self, guild_id: int, key: str) -> None:
        self.conn.execute("DELETE FROM guild_settings WHERE guild_id = ? AND key = ?",
                          (guild_id, key))
        self.conn.commit()
        self._forget_flags(key, guild_id)

    def guild_bool(self, guild_id: int, key: str, default: bool) -> bool:
        cached = self._flag_cache.get((guild_id, key, default))
        if cached is None:
            cached = config.resolve_bool(self.get_guild_setting(guild_id, key),
                                         self.get_setting(key), default)
            self._flag_cache[(guild_id, key, default)] = cached
        return cached

    def set_guild_bool(self, guild_id: int, key: str, value: bool) -> None:
        self.set_guild_setting(guild_id, key, "true" if value else "false")

    def get_bool_setting(self, key: str, default: bool) -> bool:
        value, _ = config.parse_bool(key, self.get_setting(key), default)
        return value

    def set_bool_setting(self, key: str, value: bool) -> None:
        self.set_setting(key, "true" if value else "false")

    def store_message(self, server: Union[int, str], channel: int, role: str, content: str) -> int:
        cursor = self.conn.execute(
            "INSERT INTO messages (server, channel, role, content) VALUES (?, ?, ?, ?)",
            (str(server), str(channel), role, content)
        )
        self.conn.commit()
        self.conn.execute("""
            DELETE FROM messages WHERE id IN (
                SELECT id FROM messages
                WHERE server = ? AND channel = ?
                ORDER BY id DESC
                LIMIT -1 OFFSET ?
            )
        """, (str(server), str(channel), self.max_messages))
        self.conn.commit()
        assert cursor.lastrowid is not None
        return cursor.lastrowid

    def has_message(self, message_id: int) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM messages WHERE id = ?", (message_id,)).fetchone() is not None

    def delete_message(self, message_id: int) -> None:
        self.conn.execute("DELETE FROM messages WHERE id = ?", (message_id,))
        self.conn.commit()

    def get_messages(self, server: Union[int, str], channel: int,
                     limit: Optional[int] = None) -> List[Dict[str, str]]:
        if limit is not None and limit > 0:
            cursor = self.conn.execute("""
                SELECT role, content FROM messages
                WHERE server = ? AND channel = ?
                ORDER BY id DESC
                LIMIT ?
            """, (str(server), str(channel), limit))
            rows = cursor.fetchall()
            rows.reverse()
        else:
            cursor = self.conn.execute("""
                SELECT role, content FROM messages
                WHERE server = ? AND channel = ?
                ORDER BY id ASC
            """, (str(server), str(channel)))
            rows = cursor.fetchall()
        return [{"role": row[0], "content": row[1]} for row in rows]

    def clear_channel(self, server: Union[int, str], channel: int) -> None:
        self.conn.execute(
            "DELETE FROM messages WHERE server = ? AND channel = ?",
            (str(server), str(channel))
        )
        self.conn.commit()

    def get_stats(self) -> Dict[str, int]:
        cursor = self.conn.execute(
            "SELECT COUNT(*), COUNT(DISTINCT server || '|' || channel) FROM messages"
        )
        row = cursor.fetchone()
        return {"total_messages": row[0], "active_channels": row[1]}

    def add_bot_voice_channel(self, channel_id: int, guild_id: int) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO bot_voice_channels (channel_id, guild_id) VALUES (?, ?)",
            (int(channel_id), int(guild_id))
        )
        self.conn.commit()

    def remove_bot_voice_channel(self, channel_id: int) -> None:
        self.conn.execute(
            "DELETE FROM bot_voice_channels WHERE channel_id = ?",
            (int(channel_id),)
        )
        self.conn.commit()

    def get_bot_voice_channels(self) -> List[Tuple[int, int]]:
        cursor = self.conn.execute("SELECT channel_id, guild_id FROM bot_voice_channels")
        return [(row[0], row[1]) for row in cursor.fetchall()]

    def prune_old_messages(self, days: int) -> int:
        cursor = self.conn.execute(
            "DELETE FROM messages WHERE timestamp < datetime('now', ?)",
            (f'-{days} days',)
        )
        self.conn.commit()
        return cursor.rowcount
