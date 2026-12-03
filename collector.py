"""Sync accessible Telegram dialogs to a local, structured feed."""

import argparse
import asyncio
from datetime import datetime, timedelta, timezone
from getpass import getpass
import os
import re
import sys

from telethon import TelegramClient, events, types, utils

from store import BASE, DATA, Store
from worker_lock import single_worker

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8')

if sys.stdout is None or sys.stderr is None:
    DATA.mkdir(parents=True, exist_ok=True)
    log_path = DATA / 'collector.log'
    if log_path.exists() and log_path.stat().st_size > 1_000_000:
        log_path.write_text('', encoding='utf-8')
    log = log_path.open('a', encoding='utf-8', buffering=1)
    sys.stdout = sys.stdout or log
    sys.stderr = sys.stderr or log


def settings():
    values = {}
    path = BASE / '.env'
    if path.exists():
        for line in path.read_text(encoding='utf-8-sig').splitlines():
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                key, value = line.split('=', 1)
                values[key.strip()] = value.strip()
    for key in ('TELEGRAM_API_ID', 'TELEGRAM_API_HASH', 'TELEGRAM_PHONE', 'HISTORY_DAYS'):
        if key in os.environ:
            values[key] = os.environ[key]
    api_id = values.get('TELEGRAM_API_ID', '')
    api_hash = values.get('TELEGRAM_API_HASH', '')
    days = values.get('HISTORY_DAYS', '30')
    if not re.fullmatch(r'[1-9][0-9]*', api_id):
        raise ValueError('Заполни TELEGRAM_API_ID в .env.')
    if not re.fullmatch(r'[a-fA-F0-9]{32}', api_hash):
        raise ValueError('Заполни TELEGRAM_API_HASH в .env.')
    if not re.fullmatch(r'[0-9]+', days) or int(days) > 36500:
        raise ValueError('HISTORY_DAYS должен быть целым числом от 0 до 36500.')
    return int(api_id), api_hash, values.get('TELEGRAM_PHONE', ''), int(days)


def display(entity):
    return utils.get_display_name(entity) if entity else None


def media_type(message):
    if getattr(message, 'voice', None):
        return 'voice'
    if getattr(message, 'video_note', None):
        return 'video_note'
    if getattr(message, 'photo', None):
        return 'photo'
    if getattr(message, 'video', None):
        return 'video'
    if getattr(message, 'audio', None):
        return 'audio'
    if getattr(message, 'document', None):
        return 'document'
    media = getattr(message, 'media', None)
    return type(media).__name__ if media else None


def protected(message, chat):
    media = getattr(message, 'media', None)
    return bool(getattr(message, 'noforwards', False) or getattr(chat, 'noforwards', False)
                or getattr(message, 'ttl_period', None) or getattr(media, 'ttl_seconds', None))


def message_record(message, chat, owner_id):
    chat_id = message.chat_id
    if not isinstance(chat_id, int) or not isinstance(message.id, int):
        return None
    peer = getattr(message, 'peer_id', None)
    is_channel = isinstance(peer, types.PeerChannel)
    if chat_id == owner_id:
        kind = 'saved'
    elif isinstance(peer, types.PeerUser):
        kind = 'private'
    elif isinstance(peer, types.PeerChat) or getattr(chat, 'megagroup', False):
        kind = 'group'
    else:
        kind = 'channel' if getattr(chat, 'broadcast', False) else 'group'
    sender = getattr(message, 'sender', None)
    date = getattr(message, 'date', None)
    edited = getattr(message, 'edit_date', None)
    reply = getattr(message, 'reply_to', None)
    action = getattr(message, 'action', None)
    return {
        'id': message.id,
        'chat': {'id': chat_id, 'type': kind, 'name': display(chat),
                 'username': getattr(chat, 'username', None)},
        'sent_at': date.isoformat() if date else None,
        'edited_at': edited.isoformat() if edited else None,
        'direction': 'outgoing' if getattr(message, 'out', False) else 'incoming',
        'sender': {'id': getattr(message, 'sender_id', None), 'name': display(sender)},
        'reply_to_message_id': getattr(reply, 'reply_to_msg_id', None),
        'thread_root_id': getattr(reply, 'reply_to_top_id', None),
        'forwarded': bool(getattr(message, 'fwd_from', None)),
        'text': getattr(message, 'message', None) or '',
        'media_type': media_type(message),
        'service_action': type(action).__name__ if action else None,
    }, is_channel


async def sync(non_interactive=False, watch=False):
    api_id, api_hash, phone, days = settings()
    DATA.mkdir(parents=True, exist_ok=True)
    store = Store()
    errors = []
    client = TelegramClient(str(DATA / 'telegram'), api_id, api_hash,
                            flood_sleep_threshold=60)
    owner_id = None

    async def save(message, chat=None, advance=False):
        if not isinstance(message.chat_id, int):
            return
        chat = chat or getattr(message, 'chat', None)
        if chat is None:
            chat = await message.get_chat()
        if chat is None:
            raise ValueError('Chat is unavailable')
        if protected(message, chat):
            store.skip(message.chat_id, message.id, advance=advance)
            return
        result = message_record(message, chat, owner_id)
        if result:
            record, channel = result
            store.put(record, channel, advance=advance)

    async def on_message(event):
        try:
            await save(event.message)
        except Exception as exc:
            errors.append(type(exc).__name__)
            store.set_meta('last_errors', len(errors))

    async def on_delete(event):
        try:
            store.delete(event.deleted_ids, event.chat_id)
        except Exception as exc:
            errors.append(type(exc).__name__)
            store.set_meta('last_errors', len(errors))

    try:
        await client.connect()
        if not await client.is_user_authorized():
            if non_interactive:
                print('Нет авторизованной сессии. Сначала запусти START-WINDOWS.bat.', file=sys.stderr)
                return 2
            await client.start(phone=lambda: phone or input('Номер Telegram с кодом страны: '),
                               code_callback=lambda: input('Код входа из Telegram: '),
                               password=lambda: getpass('Пароль двухэтапной защиты Telegram: '))
        me = await client.get_me()
        if me is None or me.bot:
            raise ValueError('Нужен вход в личный аккаунт Telegram, а не в аккаунт бота.')
        owner_id = me.id
        existing_owner = store.get_meta('owner_id')
        if existing_owner and int(existing_owner) != owner_id:
            raise ValueError('Эта локальная база принадлежит другому аккаунту Telegram.')
        store.set_meta('owner_id', owner_id)
        client.add_event_handler(on_message, events.NewMessage)
        client.add_event_handler(on_message, events.MessageEdited)
        client.add_event_handler(on_delete, events.MessageDeleted)
        await client.catch_up()
        initial_since = store.get_meta('initial_since')
        if initial_since is None:
            cutoff = datetime.now(timezone.utc) - timedelta(days=days) if days else None
            initial_since = int(cutoff.timestamp()) if cutoff else 0
            store.set_meta('initial_since', initial_since)
        cutoff = datetime.fromtimestamp(int(initial_since), timezone.utc) if int(initial_since) else None
        async def scan():
            counts = {'dialogs': 0, 'messages': 0}
            store.set_meta('last_started', datetime.now(timezone.utc).isoformat())
            print('Синхронизирую чаты; первая загрузка может занять время.', flush=True)
            seen = set()
            for folder in (0, 1):
                async for dialog in client.iter_dialogs(folder=folder):
                    if dialog.id in seen:
                        continue
                    seen.add(dialog.id)
                    counts['dialogs'] += 1
                    if counts['dialogs'] % 20 == 0:
                        print(f"Проверено чатов: {counts['dialogs']}; прочитано сообщений: {counts['messages']}.", flush=True)
                    try:
                        async for msg in client.iter_messages(dialog.entity, min_id=store.cursor(dialog.id),
                                                              offset_date=cutoff, reverse=True):
                            await save(msg, dialog.entity, advance=True)
                            counts['messages'] += 1
                    except Exception as exc:
                        errors.append(type(exc).__name__)
            # Give queued edit/delete updates a chance to complete.
            await asyncio.sleep(2)
            error_count = len(errors)
            store.set_meta('last_finished', datetime.now(timezone.utc).isoformat())
            store.set_meta('last_errors', error_count)
            errors.clear()
            print(f"Проверено чатов: {counts['dialogs']}; прочитано сообщений: {counts['messages']}; ошибок: {error_count}.", flush=True)
            if error_count:
                print('Некоторые события или чаты не синхронизированы; при следующей проверке будет повтор.', file=sys.stderr)
            return error_count

        error_count = await scan()
        if not watch:
            return 1 if error_count else 0
        print('Фоновое получение новых сообщений включено.', flush=True)
        while True:
            try:
                # Do not cancel Telethon's shared disconnect future on timeout.
                await asyncio.wait_for(asyncio.shield(client.disconnected), timeout=1800)
            except asyncio.TimeoutError:
                await scan()
            else:
                print('Соединение завершено; автозапуск выполнит повтор.', file=sys.stderr)
                return 1
    finally:
        await client.disconnect()
        store.close()


def main():
    parser = argparse.ArgumentParser(description='Собирает данные Telegram для Codex.')
    parser.add_argument('--non-interactive', action='store_true', help='Не запрашивать код входа.')
    parser.add_argument('--watch', action='store_true', help='Постоянно получать новые сообщения.')
    args = parser.parse_args()
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        with single_worker(DATA / 'collector.lock'):
            return asyncio.run(sync(args.non_interactive, args.watch))
    except BlockingIOError:
        print('Синхронизация уже запущена.', file=sys.stderr)
        return 3
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print('Синхронизация остановлена.', file=sys.stderr)
        return 130
    except Exception as exc:
        print(f'Ошибка синхронизации Telegram: {type(exc).__name__}.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
