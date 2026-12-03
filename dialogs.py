"""Read the local Telegram archive without opening the Telegram session."""

import argparse
from datetime import date, datetime, time, timedelta, timezone
import heapq
import json
from pathlib import Path
import re
import sqlite3
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dialog_crypto import decrypt_text
from store import DB

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

try:
    MOSCOW = ZoneInfo('Europe/Moscow')
except ZoneInfoNotFoundError:
    MOSCOW = timezone(timedelta(hours=3), 'Europe/Moscow')

LABELED_SECRET = re.compile(
    r'(?i)(\b(?:парол[ьяеюямие]*|password|passwd|api[_ -]?key|access[_ -]?token|'
    r'токен|секрет|secret|код\s+(?:входа|подтверждения|авторизации))\b\s*[:=—-]?\s*)'
    r'([^\s,;]+)'
)
ENV_SECRET = re.compile(
    r'(?im)^(\s*(?:export\s+)?[A-Za-z_][A-Za-z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|PRIVATE_KEY|API_HASH|AUTH_KEY)\s*[:=]\s*)([^\r\n]+)'
)
URL_SECRET = re.compile(r'(?i)([?&](?:pwd|password|token|access_token|api_key|secret|code)=)([^&\s]+)')
EMAIL_SECRET = re.compile(r'([\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\s+)([^\s,;]+)')


def redact(text):
    text = ENV_SECRET.sub(r'\1[скрыто]', text)
    text = LABELED_SECRET.sub(r'\1[скрыто]', text)
    text = URL_SECRET.sub(r'\1[скрыто]', text)

    def mask_email_secret(match):
        value = match.group(2)
        looks_secret = len(value) >= 6 and (
            re.search(r'[!#$%^&*=+_]', value)
            or (re.search(r'[A-Za-z]', value) and re.search(r'\d', value))
        )
        return match.group(1) + ('[скрыто]' if looks_secret else value)

    return EMAIL_SECRET.sub(mask_email_secret, text)


def norm(value):
    return (value or '').casefold().replace('ё', 'е').strip()


def name_matches(query, name):
    query, name = norm(query).lstrip('@'), norm(name)
    if query in name:
        return True
    # A simple fallback for Russian inflections: Яне → Яна, Роме → Роман.
    query_words = re.findall(r'[а-яa-z0-9_]+', query)
    words = re.findall(r'[а-яa-z0-9_]+', name)
    if not query_words:
        return False

    def match_word(word):
        if any(word in candidate for candidate in words):
            return True
        if not re.fullmatch(r'[а-я]{3,}', word):
            return False
        for ending in ('овой', 'евой', 'ому', 'ему', 'ого', 'его', 'ую', 'ая', 'ой', 'ей', 'а', 'е', 'у', 'ы', 'и'):
            if not word.endswith(ending):
                continue
            stem = word[:-len(ending)]
            if len(stem) >= 4 and any(candidate.startswith(stem) for candidate in words):
                return True
            if len(stem) >= 2:
                forms = {stem + suffix for suffix in ('а', 'е', 'у', 'ы', 'и', 'ой', 'ей', 'ан', 'ин', 'ина', 'на', 'ка', 'чка')}
                if any(candidate in forms for candidate in words):
                    return True
        return False

    return all(match_word(word) for word in query_words)


def date_bound(value, end=False):
    if not value:
        return None
    day = date.fromisoformat(value)
    return datetime.combine(day + timedelta(days=int(end)), time.min, MOSCOW).astimezone(timezone.utc)


def timestamp(record):
    value = record.get('sent_at')
    if not value:
        return datetime.min.replace(tzinfo=timezone.utc)
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def unpack(blob):
    return json.loads(decrypt_text(blob))


def visible(record, *, include_sensitive=False, max_chars=4000):
    result = dict(record)
    body = result.get('text') or ''
    if not include_sensitive:
        body = redact(body)
    result['text_truncated'] = len(body) > max_chars
    result['text'] = body[:max_chars]
    result['time_moscow'] = timestamp(record).astimezone(MOSCOW).isoformat() if record.get('sent_at') else None
    return result


class Archive:
    def __init__(self, path=DB):
        path = Path(path).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError('Архив Telegram не найден: сначала подключи сборщик на этом компьютере.')
        self.db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=30)
        self.db.row_factory = sqlite3.Row

    def close(self):
        self.db.close()

    def status(self):
        meta = dict(self.db.execute('SELECT key,value FROM metadata').fetchall())
        return {'available': True, 'messages': self.db.execute('SELECT COUNT(*) FROM messages').fetchone()[0],
                'last_started': meta.get('last_started'), 'last_finished': meta.get('last_finished'),
                'last_errors': meta.get('last_errors'), 'history_start_utc': meta.get('initial_since')}

    def chats(self, query='', limit=20, include_senders=False):
        rows = self.db.execute('''SELECT m.chat_id,m.payload,c.n FROM messages m
            JOIN (SELECT chat_id,MAX(message_id) AS mid,COUNT(*) AS n FROM messages GROUP BY chat_id) c
            ON m.chat_id=c.chat_id AND m.message_id=c.mid''')
        chats = {}
        for row in rows:
            record = unpack(row['payload'])
            chat = record.get('chat') or {}
            chats[row['chat_id']] = {'id': row['chat_id'], 'name': chat.get('name'),
                'type': chat.get('type'), 'username': chat.get('username'),
                'messages': row['n'], 'last_message_at': record.get('sent_at'),
                'matched_sender': None}
        matched = {cid for cid, chat in chats.items() if not query or
                   name_matches(query, chat['name']) or name_matches(query, chat['username'])}
        if query and include_senders:
            for row in self.db.execute('SELECT chat_id,payload FROM messages ORDER BY message_id DESC'):
                if row['chat_id'] in matched:
                    continue
                record = unpack(row['payload'])
                sender = (record.get('sender') or {}).get('name')
                if sender and name_matches(query, sender):
                    matched.add(row['chat_id'])
                    chats[row['chat_id']]['matched_sender'] = sender
        result = [chats[cid] for cid in matched]
        result.sort(key=lambda item: (item['type'] in {'private', 'saved'}, item['last_message_at'] or ''),
                    reverse=True)
        return {'chats': result[:limit], 'total_matches': len(result), 'truncated': len(result) > limit}

    def messages(self, chat_id, limit=30, before_id=None, since=None, until=None):
        low, high = date_bound(since), date_bound(until, end=True)
        if low and high and low >= high:
            raise ValueError('Начало периода позже конца.')
        sql = 'SELECT payload FROM messages WHERE chat_id=?'
        args = [chat_id]
        if before_id is not None:
            sql += ' AND message_id<?'
            args.append(before_id)
        sql += ' ORDER BY message_id DESC'
        found = []
        for row in self.db.execute(sql, args):
            record = unpack(row['payload'])
            when = timestamp(record)
            if (low and when < low) or (high and when >= high):
                continue
            found.append(record)
            if len(found) > limit:
                break
        has_more = len(found) > limit
        found = found[:limit]
        return {'chat_id': chat_id, 'messages': list(reversed(found)), 'has_more': has_more,
                'next_before_id': found[-1]['id'] if has_more else None}

    def context(self, chat_id, message_id, before=5, after=5):
        rows = self.db.execute('''SELECT payload FROM messages WHERE chat_id=? AND message_id<=?
                                  ORDER BY message_id DESC LIMIT ?''',
                               (chat_id, message_id, before + 1)).fetchall()
        previous = [unpack(row['payload']) for row in rows]
        if not previous or previous[0]['id'] != message_id:
            raise ValueError('Сообщение не найдено в локальном архиве.')
        rows = self.db.execute('''SELECT payload FROM messages WHERE chat_id=? AND message_id>?
                                  ORDER BY message_id ASC LIMIT ?''',
                               (chat_id, message_id, after)).fetchall()
        return {'chat_id': chat_id, 'messages': list(reversed(previous)) + [unpack(row['payload']) for row in rows]}

    def search(self, query, chat_id=None, limit=20, since=None, until=None):
        low, high = date_bound(since), date_bound(until, end=True)
        if low and high and low >= high:
            raise ValueError('Начало периода позже конца.')
        sql = 'SELECT chat_id,message_id,payload FROM messages'
        args = []
        if chat_id is not None:
            sql += ' WHERE chat_id=?'
            args.append(chat_id)
        candidates = []
        for row in self.db.execute(sql, args):
            record = unpack(row['payload'])
            when = timestamp(record)
            if (low and when < low) or (high and when >= high):
                continue
            if norm(query) not in norm(record.get('text')):
                continue
            item = (when, row['chat_id'], row['message_id'], record)
            if len(candidates) < limit + 1:
                heapq.heappush(candidates, item)
            elif item[:3] > candidates[0][:3]:
                heapq.heapreplace(candidates, item)
        candidates.sort(key=lambda item: item[:3], reverse=True)
        return {'messages': [item[3] for item in candidates[:limit]], 'has_more': len(candidates) > limit}


def main():
    parser = argparse.ArgumentParser(description='Поиск в локальном архиве Telegram.')
    parser.add_argument('--db', type=Path, default=DB, help=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('status')
    chats = commands.add_parser('chats')
    chats.add_argument('--name', default='')
    chats.add_argument('--include-senders', action='store_true')
    chats.add_argument('--limit', type=int, default=20)
    messages = commands.add_parser('messages')
    messages.add_argument('--chat', type=int, required=True)
    messages.add_argument('--before-id', type=int)
    messages.add_argument('--limit', type=int, default=30)
    context = commands.add_parser('context')
    context.add_argument('--chat', type=int, required=True)
    context.add_argument('--message', type=int, required=True)
    context.add_argument('--before', type=int, default=5)
    context.add_argument('--after', type=int, default=5)
    search = commands.add_parser('search')
    search.add_argument('--text', required=True)
    search.add_argument('--chat', type=int)
    search.add_argument('--limit', type=int, default=20)
    for sub in (messages, search):
        sub.add_argument('--since', help='Начало периода, YYYY-MM-DD, московское время.')
        sub.add_argument('--until', help='Последний день периода включительно, YYYY-MM-DD, московское время.')
    for sub in (messages, context, search):
        sub.add_argument('--max-chars', type=int, default=4000)
        sub.add_argument('--include-sensitive', action='store_true',
                         help='Показывать значения паролей и кодов при прямом запросе владельца.')
    args = parser.parse_args()
    if hasattr(args, 'limit') and not 1 <= args.limit <= 100:
        parser.error('limit должен быть от 1 до 100.')
    if hasattr(args, 'max_chars') and not 100 <= args.max_chars <= 50000:
        parser.error('max-chars должен быть от 100 до 50000.')
    if args.command == 'context' and not (0 <= args.before <= 50 and 0 <= args.after <= 50):
        parser.error('before и after должны быть от 0 до 50.')
    if args.command == 'search' and not args.text.strip():
        parser.error('Укажи текст поиска.')
    try:
        archive = Archive(args.db)
        try:
            if args.command == 'status':
                result = archive.status()
            elif args.command == 'chats':
                result = archive.chats(args.name, args.limit, args.include_senders)
            elif args.command == 'messages':
                result = archive.messages(args.chat, args.limit, args.before_id, args.since, args.until)
            elif args.command == 'context':
                result = archive.context(args.chat, args.message, args.before, args.after)
            else:
                result = archive.search(args.text, args.chat, args.limit, args.since, args.until)
            if 'messages' in result and isinstance(result['messages'], list):
                result['messages'] = [visible(item, include_sensitive=args.include_sensitive,
                                              max_chars=args.max_chars) for item in result['messages']]
            print(json.dumps(result, ensure_ascii=False))
            return 0
        finally:
            archive.close()
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
