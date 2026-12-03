import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from maxbot.bot import Bot, MaxAPIError
from maxbot.dispatcher import Dispatcher
from maxbot.router import Router
from maxbot.types import Message, InlineKeyboardMarkup, InlineKeyboardButton


class APITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.responses = []
        def respond(request):
            self.requests.append(request)
            return self.responses.pop(0)
        self.bot = Bot('secret', transport=httpx.MockTransport(respond))

    async def asyncTearDown(self):
        await self.bot.close()

    def reply(self, body, status=200):
        self.responses.append(httpx.Response(status, json=body))

    async def test_auth_endpoint_and_polling(self):
        self.reply({'updates': [], 'marker': 456})
        await self.bot.get_updates(marker=123, timeout=90, types=['message_created', 'bot_added'])
        req = self.requests[-1]
        self.assertEqual(req.url.host, 'platform-api2.max.ru')
        self.assertEqual(req.headers['Authorization'], 'secret')
        self.assertEqual(dict(req.url.params), {'marker': '123', 'timeout': '90', 'limit': '100', 'types': 'message_created,bot_added'})
        self.assertEqual(req.extensions['timeout']['read'], 100)

    async def test_initial_polling_omits_marker(self):
        self.reply({'updates': []})
        await self.bot.get_updates()
        self.assertNotIn('marker', self.requests[-1].url.params)

    async def test_business_error_and_http_error(self):
        for status in (200, 400):
            self.reply({'success': False, 'code': 'chat.denied', 'message': 'changed'}, status)
            with self.assertRaises(MaxAPIError) as error:
                await self.bot.delete_message('mid.1')
            self.assertEqual(error.exception.code, 'chat.denied')
            self.assertEqual(error.exception.response.status_code, status)

    async def test_non_json_server_failure(self):
        self.responses.append(httpx.Response(503, text='unavailable'))
        with self.assertRaises(httpx.HTTPStatusError):
            await self.bot.get_me()

    async def test_timeout_is_not_success(self):
        async def timeout(*args, **kwargs):
            raise httpx.ReadTimeout('timeout')
        with patch.object(self.bot.client, 'request', timeout):
            with self.assertRaises(httpx.ReadTimeout):
                await self.bot.get_me()

    async def test_recipient_validation(self):
        for kwargs in ({}, {'chat_id': 1, 'user_id': 2}):
            with self.assertRaises(ValueError):
                await self.bot.send_message(**kwargs)
        self.assertFalse(self.requests)

    async def test_edit_preserves_or_clears_attachments(self):
        for kwargs, expected in (({}, None), ({'attachments': []}, [])):
            self.reply({'success': True})
            await self.bot.update_message('mid.1', 'new', **kwargs)
            body = json.loads(self.requests[-1].content)
            self.assertEqual(body.get('attachments'), expected)

    async def test_upload_formats(self):
        with tempfile.TemporaryDirectory() as directory:
            for media_type in ('image', 'file', 'audio', 'video'):
                path = Path(directory) / ('sample.' + media_type)
                path.write_bytes(b'file')
                self.reply({'url': 'https://upload.example/path', 'token': 'from-init'})
                if media_type == 'image':
                    self.reply({'photos': {'1': {'token': 'from-upload'}}})
                elif media_type == 'file':
                    self.reply({'token': 'from-upload'})
                else:
                    self.responses.append(httpx.Response(200, text='<retval>1</retval>'))
                payload = await self.bot.upload_file(str(path), media_type)
                self.assertEqual(payload, {'token': 'from-init' if media_type in ('audio', 'video') else 'from-upload'})
                upload = self.requests[-1]
                self.assertIn('filename="sample.', upload.content.decode())
                self.assertNotIn(directory, upload.content.decode())
                self.assertTrue(upload.headers['Content-Type'].startswith('multipart/form-data;'))

    async def test_send_file_retries_by_code_and_keeps_keyboard(self):
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='ok', callback_data='ok')]])
        self.reply({'code': 'attachment.not.ready', 'message': 'arbitrary'}, 400)
        self.reply({'message': {'body': {'mid': 'mid.1'}}})
        with patch.object(self.bot, 'upload_file', AsyncMock(return_value={'token': 'file-token'})) as upload:
            with patch('maxbot.bot.asyncio.sleep', new_callable=AsyncMock) as sleep:
                result = await self.bot.send_file('sample', 'video', chat_id=1, notify=False, reply_markup=keyboard)
        self.assertIn('message', result)
        upload.assert_awaited_once()
        sleep.assert_awaited_once_with(2)
        body = json.loads(self.requests[-1].content)
        self.assertFalse(body['notify'])
        self.assertEqual(len(body['attachments']), 2)

    async def test_send_file_final_failure_raises(self):
        self.reply({'code': 'attachment.not.ready'}, 400)
        with patch.object(self.bot, 'upload_file', AsyncMock(return_value={'token': 'x'})):
            with self.assertRaises(MaxAPIError):
                await self.bot.send_file('sample', 'video', chat_id=1, max_retries=1)

    async def test_webhook_commands_and_comments(self):
        self.reply({'success': True})
        await self.bot.subscribe('https://example.com/hook', ['bot_admin_permissions_changed'], secret='hook-secret')
        self.assertEqual(json.loads(self.requests[-1].content)['secret'], 'hook-secret')
        with self.assertRaises(ValueError):
            await self.bot.subscribe('http://example.com/hook')
        self.reply({'commands': []})
        await self.bot.set_commands([])
        self.assertEqual(self.requests[-1].url.path, '/me/commands')
        self.assertEqual(self.requests[-1].method, 'PATCH')
        self.reply({'success': True})
        await self.bot.update_comment('mid.1', 'comment.1', 'new')
        self.assertEqual(self.requests[-1].url.path, '/messages/mid.1/comments')
        self.assertEqual(self.requests[-1].url.params['comment_id'], 'comment.1')

    async def test_raw_events_without_user(self):
        dp = Dispatcher(self.bot)
        self.addAsyncCleanup(dp.stop)
        router = Router()
        dp.include_router(router)
        seen = []
        @router.update('bot_added')
        async def added(update):
            seen.append(update['chat_id'])
        await dp.feed_update({'update_type': 'bot_added', 'chat_id': 1, 'timestamp': 0})
        self.assertEqual(seen, [1])

    async def test_callback_without_message(self):
        dp = Dispatcher(self.bot)
        self.addAsyncCleanup(dp.stop)
        seen = []
        @dp.callback()
        async def callback(event):
            seen.append(event.message)
        await dp.feed_update({'update_type': 'message_callback', 'callback': {'callback_id': '1', 'user': {'user_id': 1, 'first_name': 'A'}}})
        self.assertEqual(seen, [None])

    def test_new_message_fields(self):
        raw = {'body': {'mid': 'mid.1', 'text': None, 'attachments': None}, 'recipient': {'chat_id': 1, 'chat_type': 'channel'}, 'sender': {'user_id': 2, 'first_name': 'A', 'name': None}, 'link': None}
        message = Message.from_raw(raw)
        self.assertEqual(message.sender.first_name, 'A')
        self.assertEqual(message.text, '')
        self.assertEqual(message.mid, 'mid.1')
        raw['sender'] = None
        self.assertIsNone(Message.from_raw(raw).sender)

    def test_modern_buttons(self):
        button = InlineKeyboardButton(text='Copy', type='clipboard', payload='value')
        self.assertEqual(button.to_dict(), {'type': 'clipboard', 'text': 'Copy', 'payload': 'value'})


if __name__ == '__main__':
    unittest.main()
