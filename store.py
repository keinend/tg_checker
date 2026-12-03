"""Encrypted message feed and GPT state for the local Windows user."""

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from dialog_crypto import decrypt_text, encrypt_text


BASE = Path(__file__).resolve().parent
DATA = BASE / '.data'
DB = DATA / 'feed.sqlite3'


def json_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


class Store:
    def __init__(self, path=DB):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA secure_delete=ON')
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS messages(
                chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
                is_channel INTEGER NOT NULL, payload BLOB NOT NULL,
                PRIMARY KEY(chat_id, message_id)
            );
            CREATE TABLE IF NOT EXISTS changes(
                seq INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL, kind TEXT NOT NULL, changed_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS cursors(chat_id INTEGER PRIMARY KEY, message_id INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS codex_state(id INTEGER PRIMARY KEY CHECK(id=1), payload BLOB NOT NULL);
        ''')

    def close(self):
        self.db.close()

    def get_meta(self, key, default=None):
        row = self.db.execute('SELECT value FROM metadata WHERE key=?', (key,)).fetchone()
        return row['value'] if row else default

    def set_meta(self, key, value):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (key, str(value)))

    def cursor(self, chat_id):
        row = self.db.execute('SELECT message_id FROM cursors WHERE chat_id=?', (chat_id,)).fetchone()
        return row['message_id'] if row else 0

    def _advance(self, chat_id, message_id):
        self.db.execute('''INSERT INTO cursors VALUES (?,?) ON CONFLICT(chat_id)
                           DO UPDATE SET message_id=MAX(message_id,excluded.message_id)''',
                        (chat_id, message_id))

    def _change(self, chat_id, message_id, kind):
        self.db.execute('INSERT INTO changes(chat_id,message_id,kind,changed_at) VALUES (?,?,?,?)',
                        (chat_id, message_id, kind, datetime.now(timezone.utc).isoformat()))

    def put(self, record, is_channel, *, advance=False):
        chat_id, message_id = record['chat']['id'], record['id']
        payload = json_text(record)
        with self.db:
            row = self.db.execute('SELECT payload FROM messages WHERE chat_id=? AND message_id=?',
                                  (chat_id, message_id)).fetchone()
            if row is None or decrypt_text(row['payload']) != payload:
                self.db.execute('''INSERT INTO messages VALUES (?,?,?,?)
                    ON CONFLICT(chat_id,message_id) DO UPDATE SET
                    is_channel=excluded.is_channel,payload=excluded.payload''',
                    (chat_id, message_id, int(is_channel), encrypt_text(payload)))
                self._change(chat_id, message_id, 'new' if row is None else 'updated')
            if advance:
                self._advance(chat_id, message_id)

    def skip(self, chat_id, message_id, *, advance=False):
        # Do not keep content if Telegram later marks it as protected or ephemeral.
        with self.db:
            removed = self.db.execute('DELETE FROM messages WHERE chat_id=? AND message_id=?',
                                      (chat_id, message_id)).rowcount
            if removed:
                self._change(chat_id, message_id, 'deleted')
            if advance:
                self._advance(chat_id, message_id)

    def delete(self, message_ids, chat_id=None):
        with self.db:
            for message_id in message_ids:
                if chat_id is None:
                    rows = self.db.execute('SELECT chat_id FROM messages WHERE is_channel=0 AND message_id=?',
                                           (message_id,)).fetchall()
                else:
                    rows = self.db.execute('SELECT chat_id FROM messages WHERE chat_id=? AND message_id=?',
                                           (chat_id, message_id)).fetchall()
                for row in rows:
                    self.db.execute('DELETE FROM messages WHERE chat_id=? AND message_id=?',
                                    (row['chat_id'], message_id))
                    self._change(row['chat_id'], message_id, 'deleted')

    def feed(self, after=0, limit=100):
        rows = self.db.execute('''SELECT c.*,m.payload FROM changes c
            LEFT JOIN messages m ON m.chat_id=c.chat_id AND m.message_id=c.message_id
            WHERE c.seq>? ORDER BY c.seq LIMIT ?''', (after, limit + 1)).fetchall()
        more = len(rows) > limit
        rows = rows[:limit]
        events = [{'sequence': r['seq'], 'change': r['kind'], 'changed_at': r['changed_at'],
                   'chat_id': r['chat_id'], 'message_id': r['message_id'],
                   'message': json.loads(decrypt_text(r['payload'])) if r['payload'] is not None else None}
                  for r in rows]
        return {'events': events, 'next_after': rows[-1]['seq'] if rows else after, 'has_more': more}

    def recent_feed(self, after, since, limit=100, scan_limit=100000):
        """Advance over old imported history while returning genuinely recent events."""
        if since.tzinfo is None:
            raise ValueError('Время начала должно содержать часовой пояс.')
        events = []
        cursor = after
        scanned = 0
        rows = self.db.execute('''SELECT c.*,m.payload FROM changes c
            LEFT JOIN messages m ON m.chat_id=c.chat_id AND m.message_id=c.message_id
            WHERE c.seq>? ORDER BY c.seq LIMIT ?''', (after, scan_limit))
        for row in rows:
            cursor = row['seq']
            scanned += 1
            message = json.loads(decrypt_text(row['payload'])) if row['payload'] is not None else None
            if message is None:
                when = datetime.fromisoformat(row['changed_at'].replace('Z', '+00:00'))
                eligible = when >= since
            else:
                eligible = False
                for key in ('sent_at', 'edited_at'):
                    value = message.get(key)
                    if not value:
                        continue
                    try:
                        when = datetime.fromisoformat(value.replace('Z', '+00:00'))
                        if when.tzinfo is not None and when >= since:
                            eligible = True
                    except (TypeError, ValueError):
                        continue
            if eligible:
                events.append({'sequence': row['seq'], 'change': row['kind'], 'changed_at': row['changed_at'],
                               'chat_id': row['chat_id'], 'message_id': row['message_id'], 'message': message})
                if len(events) >= limit:
                    break
        more = bool(self.db.execute('SELECT 1 FROM changes WHERE seq>? LIMIT 1', (cursor,)).fetchone())
        return {'events': events, 'next_after': cursor, 'has_more': more, 'scanned': scanned}

    def get_state(self):
        row = self.db.execute('SELECT payload FROM codex_state WHERE id=1').fetchone()
        return json.loads(decrypt_text(row['payload'])) if row else {'cursor': 0, 'tasks': []}

    def save_state(self, state):
        if (not isinstance(state, dict) or type(state.get('cursor')) is not int
                or state['cursor'] < 0 or not isinstance(state.get('tasks'), list)):
            raise ValueError('Ожидается объект с неотрицательным cursor и списком tasks.')
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO codex_state VALUES (1,?)',
                            (encrypt_text(json_text(state)),))
