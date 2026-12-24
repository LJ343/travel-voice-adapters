"""Bounded, expiring internal tool history. Identity = proxy credential + session ID."""
import hashlib
import json
import os
import sqlite3
import time


class SessionConflict(Exception):
    pass


class SessionStore:
    def __init__(self, settings):
        self.s = settings
        self.s.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = self.s.state_dir / "sessions.sqlite3"
        with self.connect() as db:
            db.execute("PRAGMA max_page_count=32768")  # about 128 MiB, bounded independently of logs
            db.execute("CREATE TABLE IF NOT EXISTS sessions (key TEXT PRIMARY KEY, updated REAL, public TEXT, internal TEXT)")
        os.chmod(self.path, 0o600)
        self.active = set()  # service explicitly uses one worker

    def connect(self):
        db = sqlite3.connect(self.path, timeout=2)
        db.execute("PRAGMA max_page_count=32768")
        db.execute("PRAGMA secure_delete=ON")
        return db

    @staticmethod
    def identity(credential, session_id):
        return hashlib.sha256((credential + "\0" + session_id).encode()).hexdigest()

    def claim(self, key):
        if key in self.active:
            raise SessionConflict("同一会话已有请求正在处理，请等待完成")
        self.active.add(key)

    def release(self, key):
        self.active.discard(key)

    def history(self, key, incoming, *, terminal=False):
        with self.connect() as db:
            now = time.time()
            db.execute("DELETE FROM sessions WHERE updated < ?", (now - self.s.session_ttl,))
            row = db.execute("SELECT updated, public, internal FROM sessions WHERE key=?", (key,)).fetchone()
            if terminal and (not row or now - row[0] >= self.s.terminal_session_idle):
                if row:
                    db.execute("DELETE FROM sessions WHERE key=?", (key,))
                # The terminal can keep sending its old messages after we end a conversation.
                fresh = [message for message in incoming[:-1] if message["role"] == "system"] + incoming[-1:]
                return fresh, fresh.copy()
        if not row:
            return incoming.copy(), incoming.copy()
        public, internal = map(json.loads, row[1:])
        # A single new user message is an explicit session-mode continuation.
        if len(incoming) == 1 and incoming[0]["role"] == "user":
            return public + incoming, internal + incoming
        if incoming[:len(public)] == public and len(incoming) > len(public):
            suffix = incoming[len(public):]
            return incoming.copy(), internal + suffix
        if terminal:
            # Locate the last completed exchange when the terminal includes an older prefix.
            for end in range(len(incoming) - 1, 1, -1):
                if incoming[end - 2:end] == public[-2:]:
                    suffix = incoming[end:]
                    return public + suffix, internal + suffix
            return public + incoming[-1:], internal + incoming[-1:]
        raise SessionConflict("会话历史与已保存记录不一致；请传完整历史或使用新的session_id")

    def clear(self, key):
        with self.connect() as db:
            db.execute("DELETE FROM sessions WHERE key=?", (key,))

    def save(self, key, public, internal, *, terminal=False):
        p = json.dumps(public, ensure_ascii=False)
        i = json.dumps(internal, ensure_ascii=False)
        if len((p + i).encode()) > self.s.max_session_bytes:
            if terminal:
                self.clear(key)
                return
            raise SessionConflict("会话已达到容量上限，请开启新会话；当前回答未写入历史")
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO sessions VALUES(?,?,?,?)", (key, time.time(), p, i))
            db.execute("DELETE FROM sessions WHERE key IN (SELECT key FROM sessions ORDER BY updated DESC LIMIT -1 OFFSET ?)", (self.s.max_sessions,))
