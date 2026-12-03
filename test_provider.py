import asyncio
from contextlib import redirect_stdout
from datetime import datetime, timezone
import io
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from telethon.tl.types import PeerChannel, PeerUser

import collector
import dialogs
from store import Store


def record(chat, message, text='тест'):
    return {'id': message, 'chat': {'id': chat}, 'text': text}


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'feed.sqlite3'
        self.store = Store(self.path)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_updates_are_idempotent_and_do_not_advance_history_cursor(self):
        self.store.put(record(1, 3, 'новое'), False)
        self.assertEqual(self.store.cursor(1), 0)
        self.store.put(record(1, 2, 'ранее'), False, advance=True)
        self.store.put(record(1, 3, 'новое'), False, advance=True)
        self.assertEqual(self.store.cursor(1), 3)
        page = self.store.feed(0, 1)
        self.assertTrue(page['has_more'])
        self.assertEqual(page['events'][0]['message']['text'], 'новое')
        self.assertEqual(len(self.store.feed(0, 20)['events']), 2)
        self.store.put(record(1, 3, 'исправлено'), False)
        self.assertEqual(self.store.feed(2)['events'][0]['change'], 'updated')

    def test_delete_without_chat_does_not_delete_channel_with_same_id(self):
        self.store.put(record(123, 7), False, advance=True)
        self.store.put(record(-100456, 7), True, advance=True)
        self.store.delete([7])
        result = self.store.feed(0, 20)
        self.assertIsNone(result['events'][0]['message'])
        self.assertEqual(result['events'][1]['message']['chat']['id'], -100456)
        self.assertEqual(result['events'][-1]['change'], 'deleted')

    def test_contents_and_codex_state_are_encrypted(self):
        secret = 'Уникальный закрытый текст 928374'
        self.store.put(record(9, 4, secret), False, advance=True)
        state = {'cursor': 1, 'tasks': [{'summary': secret}]}
        self.store.save_state(state)
        self.assertEqual(self.store.get_state(), state)
        self.store.db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        self.assertNotIn(secret.encode('utf-8'), self.path.read_bytes())
        with self.assertRaises(ValueError):
            self.store.save_state({'cursor': -1, 'tasks': []})

    def test_recent_feed_skips_old_history_without_skipping_new_or_edited_messages(self):
        old = dict(record(1, 1, 'старое'), sent_at='2026-11-25T12:00:00+00:00')
        new = dict(record(1, 2, 'новое'), sent_at='2026-11-28T19:10:00+00:00')
        edited = dict(record(1, 3, 'правка'), sent_at='2026-11-25T12:00:00+00:00',
                      edited_at='2026-11-28T19:20:00+00:00')
        for item in (old, new, edited):
            self.store.put(item, False)
        since = datetime.fromisoformat('2026-11-28T19:00:00+00:00')
        first = self.store.recent_feed(0, since, limit=1, scan_limit=10)
        self.assertEqual(first['events'][0]['message_id'], 2)
        self.assertEqual(first['next_after'], 2)
        self.assertTrue(first['has_more'])
        second = self.store.recent_feed(first['next_after'], since, limit=10, scan_limit=10)
        self.assertEqual(second['events'][0]['message_id'], 3)
        self.assertFalse(second['has_more'])
        bounded = self.store.recent_feed(0, since, limit=10, scan_limit=1)
        self.assertEqual(bounded['events'], [])
        self.assertEqual(bounded['next_after'], 1)
        self.assertTrue(bounded['has_more'])


class FakeMessage:
    def __init__(self, chat_id, message_id, peer, text):
        self.chat_id, self.id, self.peer_id = chat_id, message_id, peer
        self.message, self.date = text, datetime.now(timezone.utc)
        self.edit_date, self.out, self.sender_id = None, False, 50
        self.sender = self.reply_to = self.action = self.fwd_from = None
        self.media = self.photo = self.video = self.audio = self.document = None
        self.voice = self.video_note = None
        self.noforwards = False


class SyncTests(unittest.TestCase):
    def test_sync_archived_and_main_chats_then_resume_new_messages(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'feed.sqlite3'
            private = SimpleNamespace(name='Личный', username=None, noforwards=False)
            channel = SimpleNamespace(name='Канал', username='channel', noforwards=False,
                                      broadcast=True, megagroup=False)
            dialog_a = SimpleNamespace(id=123, entity=private)
            dialog_b = SimpleNamespace(id=-100456, entity=channel)
            histories = {
                123: [FakeMessage(123, 3, PeerUser(123), 'один')],
                -100456: [FakeMessage(-100456, 8, PeerChannel(456), 'два')],
            }

            class Client:
                def __init__(self, *args, **kwargs):
                    pass

                async def connect(self):
                    pass

                async def disconnect(self):
                    pass

                async def is_user_authorized(self):
                    return True

                async def get_me(self):
                    return SimpleNamespace(id=999, bot=False)

                def add_event_handler(self, *args):
                    pass

                async def catch_up(self):
                    pass

                async def iter_dialogs(self, folder):
                    yield dialog_a if folder == 0 else dialog_b

                async def iter_messages(self, entity, min_id, offset_date, reverse):
                    chat_id = 123 if entity is private else -100456
                    for message in histories[chat_id]:
                        if message.id > min_id:
                            yield message

            async def no_sleep(_):
                pass

            with patch.object(collector, 'DATA', Path(tmp)), \
                 patch.object(collector, 'Store', lambda: Store(db_path)), \
                 patch.object(collector, 'TelegramClient', Client), \
                 patch.object(collector, 'settings', lambda: (1, 'x' * 32, '', 30)), \
                 patch.object(collector, 'display', lambda x: x.name if x else None), \
                 patch.object(collector.asyncio, 'sleep', no_sleep), redirect_stdout(io.StringIO()):
                self.assertEqual(asyncio.run(collector.sync(True)), 0)
                histories[123].append(FakeMessage(123, 4, PeerUser(123), 'три'))
                self.assertEqual(asyncio.run(collector.sync(True)), 0)

            store = Store(db_path)
            try:
                events = store.feed(0, 20)['events']
                self.assertEqual(len(events), 3)
                self.assertEqual({e['message']['chat']['type'] for e in events}, {'private', 'channel'})
                self.assertEqual(store.cursor(123), 4)
                self.assertEqual(store.cursor(-100456), 8)
            finally:
                store.close()


class DialogArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'feed.sqlite3'
        store = Store(self.path)
        for chat_id, message_id, chat_name, chat_type, sender, when, text in [
            (123, 1, 'Яна Прокофьева', 'private', 'Яна Прокофьева', '2026-11-27T22:30:00+00:00', 'Привет!'),
            (123, 2, 'Яна Прокофьева', 'private', 'Алексей', '2026-11-28T10:00:00+00:00', 'Встреча завтра'),
            (123, 3, 'Яна Прокофьева', 'private', 'Яна Прокофьева', '2026-11-28T21:30:00+00:00', 'Договор'),
            (-1008, 1, 'Рабочая команда', 'group', 'Яна Прокофьева', '2026-11-28T11:00:00+00:00', 'Встреча в понедельник'),
        ]:
            store.put({'id': message_id, 'chat': {'id': chat_id, 'name': chat_name, 'type': chat_type},
                       'sender': {'name': sender}, 'sent_at': when, 'text': text}, chat_id < 0)
        store.close()
        self.archive = dialogs.Archive(self.path)

    def tearDown(self):
        self.archive.close()
        self.tmp.cleanup()

    def test_name_inflection_and_search_by_group_sender(self):
        self.assertFalse(dialogs.name_matches('Яне', 'Яндекс ID'))
        self.assertTrue(dialogs.name_matches('Роме', 'Роман'))
        self.assertTrue(dialogs.name_matches('Яне Прокофьевой', 'Яна Прокофьева'))
        direct = self.archive.chats('Яне')
        self.assertEqual([c['id'] for c in direct['chats']], [123])
        with_groups = self.archive.chats('Яне', include_senders=True)
        self.assertEqual({c['id'] for c in with_groups['chats']}, {123, -1008})

    def test_calendar_dates_pagination_and_context(self):
        result = self.archive.messages(123, limit=1, since='2026-11-28', until='2026-11-28')
        self.assertEqual(result['messages'][0]['id'], 2)
        self.assertTrue(result['has_more'])
        older = self.archive.messages(123, before_id=result['next_before_id'], since='2026-11-28')
        self.assertEqual(older['messages'][0]['id'], 1)
        self.assertEqual([m['id'] for m in self.archive.context(123, 2, 1, 1)['messages']], [1, 2, 3])

    def test_search_and_secret_masking(self):
        result = self.archive.search('встреча', limit=1)
        self.assertEqual(result['messages'][0]['chat']['id'], -1008)
        self.assertTrue(result['has_more'])
        text = 'Пароль: abc1234; user@example.com secret#42; https://example.com/?pwd=private\nTELEGRAM_BOT_TOKEN=7654321:abcdef'
        masked = dialogs.redact(text)
        self.assertNotIn('abc1234', masked)
        self.assertNotIn('secret#42', masked)
        self.assertNotIn('pwd=private', masked)
        self.assertNotIn('7654321:abcdef', masked)

    def test_archive_connection_is_read_only(self):
        with self.assertRaises(sqlite3.OperationalError):
            self.archive.db.execute("DELETE FROM messages")


class MoreSyncTests(unittest.TestCase):
    def test_protected_or_temporary_messages_are_not_saved(self):
        chat = SimpleNamespace(noforwards=False)
        message = FakeMessage(1, 1, PeerUser(1), 'secret')
        message.noforwards = True
        self.assertTrue(collector.protected(message, chat))
        message.noforwards = False
        message.ttl_period = 60
        self.assertTrue(collector.protected(message, chat))

    def test_watch_receives_a_live_message_and_stops_on_disconnect(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'feed.sqlite3'
            chat = SimpleNamespace(name='Личный', username=None, noforwards=False)
            message = FakeMessage(123, 9, PeerUser(123), 'новое сообщение')
            message.chat = chat

            class Client:
                def __init__(self, *args, **kwargs):
                    self.disconnected = asyncio.get_running_loop().create_future()
                    self.handlers = {}

                async def connect(self):
                    pass

                async def disconnect(self):
                    pass

                async def is_user_authorized(self):
                    return True

                async def get_me(self):
                    return SimpleNamespace(id=999, bot=False)

                def add_event_handler(self, handler, event_type):
                    self.handlers[event_type] = handler

                async def catch_up(self):
                    async def receive():
                        await self.handlers[collector.events.NewMessage](SimpleNamespace(message=message))
                        self.disconnected.set_result(None)
                    asyncio.get_running_loop().call_soon(lambda: asyncio.create_task(receive()))

                async def iter_dialogs(self, folder):
                    if False:
                        yield None

            async def no_sleep(_):
                pass

            with patch.object(collector, 'DATA', Path(tmp)), \
                 patch.object(collector, 'Store', lambda: Store(db_path)), \
                 patch.object(collector, 'TelegramClient', Client), \
                 patch.object(collector, 'settings', lambda: (1, 'x' * 32, '', 30)), \
                 patch.object(collector, 'display', lambda x: x.name if x else None), \
                 patch.object(collector.asyncio, 'sleep', no_sleep), redirect_stdout(io.StringIO()):
                self.assertEqual(asyncio.run(collector.sync(True, True)), 1)

            store = Store(db_path)
            try:
                self.assertEqual(store.feed(0)['events'][0]['message']['text'], 'новое сообщение')
                self.assertEqual(store.cursor(123), 0)
            finally:
                store.close()


if __name__ == '__main__':
    unittest.main()
