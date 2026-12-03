"""Read structured messages and save Codex's analysis cursor."""

import argparse
from datetime import datetime
import json
import sys

from dialogs import redact
from store import DB, Store

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')
if hasattr(sys.stdin, 'reconfigure'):
    sys.stdin.reconfigure(encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description='Локальные данные Telegram для Codex.')
    sub = parser.add_subparsers(dest='command', required=True)
    feed = sub.add_parser('read', help='Читать порцию изменений в JSON.')
    feed.add_argument('--after', type=int, default=0)
    feed.add_argument('--limit', type=int, default=100)
    recent = sub.add_parser('recent', help='Новые сообщения поверх фоновой загрузки истории.')
    recent.add_argument('--after', type=int, default=0)
    recent.add_argument('--limit', type=int, default=100)
    recent.add_argument('--scan-limit', type=int, default=100000)
    recent.add_argument('--since', required=True, help='ISO 8601 со смещением часового пояса.')
    sub.add_parser('state-get', help='Получить зашифрованное состояние Codex.')
    sub.add_parser('state-save', help='Прочитать новое состояние JSON из stdin.')
    sub.add_parser('status', help='Показать состояние синхронизации.')
    args = parser.parse_args()
    if args.command in {'read', 'recent'} and (args.after < 0 or not 1 <= args.limit <= 500):
        parser.error('after должен быть >= 0, limit — от 1 до 500.')
    if args.command == 'recent' and not 1 <= args.scan_limit <= 200000:
        parser.error('scan-limit должен быть от 1 до 200000.')
    if not DB.exists():
        print(json.dumps({'available': False, 'reason': 'Сначала запусти START-WINDOWS.bat.'}, ensure_ascii=False))
        return 2
    store = Store()
    try:
        if args.command == 'read':
            result = store.feed(args.after, args.limit)
        elif args.command == 'recent':
            since = datetime.fromisoformat(args.since.replace('Z', '+00:00'))
            result = store.recent_feed(args.after, since, args.limit, args.scan_limit)
        elif args.command == 'state-get':
            result = store.get_state()
        elif args.command == 'state-save':
            state = json.load(sys.stdin)
            store.save_state(state)
            result = {'saved': True}
        else:
            result = {'available': True, 'last_started': store.get_meta('last_started'),
                      'last_finished': store.get_meta('last_finished'),
                      'last_errors': store.get_meta('last_errors'),
                      'latest_sequence': store.db.execute('SELECT COALESCE(MAX(seq),0) FROM changes').fetchone()[0]}
        for event in result.get('events', []):
            if event.get('message') and isinstance(event['message'].get('text'), str):
                event['message']['text'] = redact(event['message']['text'])
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (ValueError, json.JSONDecodeError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    finally:
        store.close()


if __name__ == '__main__':
    sys.exit(main())
