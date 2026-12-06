"""Private Telegram conversation store; separate from Hub web conversations."""

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path


class TelegramStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, selected_model TEXT NOT NULL DEFAULT '', active_id INTEGER);
            CREATE TABLE IF NOT EXISTS conversations (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, title TEXT NOT NULL, model_id TEXT NOT NULL DEFAULT '', settings TEXT NOT NULL DEFAULT '{}', created REAL NOT NULL, updated REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE, role TEXT NOT NULL, content TEXT NOT NULL, image TEXT, created REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS telegram_conversations_user ON conversations(user_id, updated DESC);
            CREATE INDEX IF NOT EXISTS telegram_messages_conversation ON messages(conversation_id, id);
        """)
        self.db.execute("PRAGMA user_version=1")

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        else:
            self.db.execute("COMMIT")

    def user(self, uid):
        self.db.execute("INSERT OR IGNORE INTO users(id) VALUES (?)", (uid,))
        return dict(self.db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone())

    def select_model(self, uid, model):
        user = self.user(uid)
        with self.transaction():
            self.db.execute("UPDATE users SET selected_model=? WHERE id=?", (model, uid))
            if user["active_id"]:
                self.db.execute("UPDATE conversations SET model_id=? WHERE id=? AND user_id=?", (model, user["active_id"], uid))

    def new(self, uid, model):
        self.user(uid)
        now = time.time()
        with self.transaction():
            cur = self.db.execute("INSERT INTO conversations(user_id,title,model_id,created,updated) VALUES (?,?,?,?,?)", (uid, "Новый диалог", model, now, now))
            cid = cur.lastrowid
            self.db.execute("UPDATE users SET active_id=? WHERE id=?", (cid, uid))
        return cid

    def active(self, uid):
        u = self.user(uid)
        return self.get(uid, u["active_id"]) if u["active_id"] else None

    def get(self, uid, cid):
        row = self.db.execute("SELECT * FROM conversations WHERE id=? AND user_id=?", (cid, uid)).fetchone()
        return dict(row) if row else None

    def choose(self, uid, cid):
        conversation = self.get(uid, cid)
        if not conversation:
            return False
        self.db.execute("UPDATE users SET active_id=?,selected_model=? WHERE id=?", (cid, conversation["model_id"], uid))
        return True

    def list(self, uid, page=0):
        return [dict(r) for r in self.db.execute("SELECT * FROM conversations WHERE user_id=? ORDER BY updated DESC LIMIT 8 OFFSET ?", (uid, max(0, page)*8))]

    def rename(self, uid, cid, title):
        self.db.execute("UPDATE conversations SET title=?,updated=? WHERE id=? AND user_id=?", (title[:120], time.time(), cid, uid))

    def delete(self, uid, cid):
        with self.transaction():
            self.db.execute("DELETE FROM conversations WHERE id=? AND user_id=?", (cid, uid))
            self.db.execute("UPDATE users SET active_id=NULL WHERE id=? AND active_id=?", (uid, cid))

    def settings(self, uid, cid):
        row = self.get(uid, cid)
        return json.loads(row["settings"]) if row else {}

    def set_setting(self, uid, cid, key, value):
        data = self.settings(uid, cid)
        data[key] = value
        self.db.execute("UPDATE conversations SET settings=? WHERE id=? AND user_id=?", (json.dumps(data), cid, uid))

    def add(self, uid, cid, role, content, image=None):
        if not self.get(uid, cid):
            raise ValueError("Conversation not found")
        now = time.time()
        with self.transaction():
            self.db.execute("INSERT INTO messages(conversation_id,role,content,image,created) VALUES (?,?,?,?,?)", (cid, role, content, image, now))
            self.db.execute("UPDATE conversations SET updated=? WHERE id=?", (now, cid))
            if role == "user":
                self.db.execute("UPDATE conversations SET title=? WHERE id=? AND title=?", (content[:80].strip() or "Изображение", cid, "Новый диалог"))

    def messages(self, uid, cid):
        if not self.get(uid, cid):
            return []
        return [dict(r) for r in self.db.execute("SELECT role,content,image FROM messages WHERE conversation_id=? ORDER BY id", (cid,))]

    def close(self):
        self.db.close()
