import asyncio
import logging
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from maxbot.dispatcher import Dispatcher, DispatcherStopped, get_current_dispatcher
from maxbot.filters import F, Command, TextStartsFilter, StateFilter, check_filter
from maxbot.fsm import MemoryStorage, StorageKey, State, StatesGroup, RedisStorage
from maxbot.router import Router
from maxbot.types import Message, Callback, User


def update(chat=1, sequence=0, user=10, text='hello'):
    return {'update_type': 'message_created', 'sequence': sequence,
            'message': {'recipient': {'chat_id': chat, 'chat_type': 'chat'},
                        'sender': {'user_id': user, 'first_name': 'User'} if user is not None else None,
                        'body': {'mid': f'mid.{sequence}', 'text': text}}}


class Form(StatesGroup):
    name = State()
    age = State()


class DispatcherTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dispatchers = []

    def dispatcher(self, **kwargs):
        dp = Dispatcher(SimpleNamespace(token='test', get_me=AsyncMock(return_value={'user_id': 1})), **kwargs)
        self.dispatchers.append(dp)
        return dp

    async def asyncTearDown(self):
        for dp in self.dispatchers:
            await dp.stop(timeout=0.1)

    async def test_backpressure_includes_running_events(self):
        dp = self.dispatcher(workers=1, queue_size=1)
        started, release = asyncio.Event(), asyncio.Event()
        @dp.update()
        async def handler(event):
            started.set()
            await release.wait()
        await dp.enqueue_update(update())
        await asyncio.wait_for(started.wait(), 1)
        producer = asyncio.create_task(dp.enqueue_update(update(2)))
        await asyncio.sleep(0)
        self.assertFalse(producer.done())
        self.assertEqual(dp.pending_count, 1)
        release.set()
        await asyncio.wait_for(producer, 1)
        await asyncio.wait_for(dp.wait_idle(), 1)
        self.assertEqual(dp.pending_count, 0)

    async def test_fifo_chat_without_blocking_other_chats(self):
        dp = self.dispatcher(workers=2)
        started, release, other = asyncio.Event(), asyncio.Event(), asyncio.Event()
        seen = []
        @dp.update()
        async def handler(event):
            chat = event['message']['recipient']['chat_id']
            seq = event['sequence']
            if chat == 1 and seq == 0:
                started.set()
                await release.wait()
            if chat == 2:
                other.set()
            seen.append((chat, seq))
        await dp.enqueue_update(update(1, 0))
        await asyncio.wait_for(started.wait(), 1)
        for seq in range(1, 10):
            await dp.enqueue_update(update(1, seq))
        await dp.enqueue_update(update(2, 0))
        await asyncio.wait_for(other.wait(), 1)
        self.assertEqual(seen, [(2, 0)])
        release.set()
        await asyncio.wait_for(dp.wait_idle(), 1)
        self.assertEqual([seq for chat, seq in seen if chat == 1], list(range(10)))
        self.assertFalse(dp._pending)

    async def test_parallel_feed_updates_share_fifo(self):
        dp = self.dispatcher(workers=3)
        seen = []
        @dp.update()
        async def handler(event):
            await asyncio.sleep(0)
            seen.append(event['sequence'])
        await asyncio.gather(*(dp.feed_update(update(1, n)) for n in range(20)))
        self.assertEqual(seen, list(range(20)))

    async def test_semaphore_limits_distinct_chats(self):
        dp = self.dispatcher(workers=5, max_tasks=2)
        running, maximum = 0, 0
        release, two_started = asyncio.Event(), asyncio.Event()
        @dp.update()
        async def handler(event):
            nonlocal running, maximum
            running += 1
            maximum = max(maximum, running)
            if running == 2:
                two_started.set()
            await release.wait()
            running -= 1
        for n in range(10):
            await dp.enqueue_update(update(n))
        await asyncio.wait_for(two_started.wait(), 1)
        release.set()
        await asyncio.wait_for(dp.wait_idle(), 1)
        self.assertEqual(maximum, 2)

    async def test_stop_drains_and_rejects_waiting_producers(self):
        dp = self.dispatcher(workers=1, queue_size=2)
        started, release = asyncio.Event(), asyncio.Event()
        seen = []
        @dp.update()
        async def handler(event):
            started.set()
            await release.wait()
            seen.append(event['sequence'])
        await dp.enqueue_update(update(sequence=1))
        await dp.enqueue_update(update(sequence=2))
        await asyncio.wait_for(started.wait(), 1)
        producer = asyncio.create_task(dp.enqueue_update(update(sequence=3)))
        await asyncio.sleep(0)
        stopping = asyncio.create_task(dp.stop())
        with self.assertRaises(DispatcherStopped):
            await asyncio.wait_for(producer, 1)
        self.assertFalse(stopping.done())
        release.set()
        await asyncio.wait_for(stopping, 1)
        self.assertEqual(seen, [1, 2])
        self.assertFalse(dp._workers)
        await asyncio.wait_for(dp.queue.join(), 1)
        with self.assertRaises(DispatcherStopped):
            await dp.enqueue_update(update())
        await dp.start()
        await dp.feed_update(update(sequence=4))
        self.assertEqual(seen, [1, 2, 4])

    async def test_timeout_cancels_running_and_queued_feed(self):
        dp = self.dispatcher(workers=1)
        started, cancelled = asyncio.Event(), asyncio.Event()
        @dp.update()
        async def handler(event):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        first = asyncio.create_task(dp.feed_update(update()))
        await asyncio.wait_for(started.wait(), 1)
        second = asyncio.create_task(dp.feed_update(update(sequence=1)))
        await asyncio.sleep(0)
        with self.assertLogs('maxbot.dispatcher', level='WARNING'):
            await dp.stop(timeout=0.01)
        results = await asyncio.gather(first, second, return_exceptions=True)
        self.assertTrue(all(isinstance(result, DispatcherStopped) for result in results))
        self.assertTrue(cancelled.is_set())
        self.assertEqual(dp.pending_count, 0)
        self.assertFalse(dp._pending)
        await asyncio.wait_for(dp.queue.join(), 1)

    async def test_cancelling_feed_does_not_drop_accepted_event(self):
        dp = self.dispatcher()
        started, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
        @dp.update()
        async def handler(event):
            started.set()
            await release.wait()
            finished.set()
        caller = asyncio.create_task(dp.feed_update(update()))
        await asyncio.wait_for(started.wait(), 1)
        caller.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await caller
        release.set()
        await asyncio.wait_for(dp.wait_idle(), 1)
        self.assertTrue(finished.is_set())

    async def test_error_policy_raise_and_worker_survives(self):
        dp = self.dispatcher(error_policy='raise')
        @dp.message()
        async def handler(event):
            if event.text == 'bad':
                raise ValueError('boom')
        with self.assertLogs('maxbot.dispatcher', level='ERROR'):
            with self.assertRaisesRegex(ValueError, 'boom'):
                await dp.feed_update(update(text='bad'))
        await dp.feed_update(update(text='ok'))
        self.assertTrue(all(not task.done() for task in dp._workers))

    async def test_router_error_handler_marks_handled(self):
        dp = self.dispatcher(error_policy='raise')
        router, seen = Router(), []
        dp.include_router(router)
        @dp.message()
        async def broken(event):
            raise ValueError('handled')
        @router.error()
        async def on_error(error):
            seen.append(error)
            self.assertIs(get_current_dispatcher(), dp)
            return True
        await dp.feed_update(update())
        self.assertEqual(str(seen[0].exception), 'handled')
        self.assertIs(seen[0].handler, broken)
        self.assertIsInstance(seen[0].event, Message)
        with self.assertRaises(RuntimeError):
            get_current_dispatcher()

    async def test_filter_and_parse_errors_reach_error_handlers(self):
        dp = self.dispatcher()
        seen = []
        def filter_(event):
            raise LookupError('filter')
        @dp.message(filter_)
        async def ignored(event):
            self.fail('should not run')
        @dp.error()
        async def errors(error):
            seen.append(error.exception)
            return True
        await dp.feed_update(update())
        await dp.feed_update({'update_type': 'message_created', 'message': {}})
        self.assertIsInstance(seen[0], LookupError)
        self.assertIsInstance(seen[1], KeyError)

    async def test_log_policy_and_failing_error_handler(self):
        dp = self.dispatcher()
        @dp.update()
        async def broken(event):
            raise ValueError('original')
        @dp.error()
        async def bad_error_handler(error):
            raise RuntimeError('error-handler')
        with self.assertLogs('maxbot.dispatcher', level='ERROR') as logs:
            await dp.feed_update(update())
        self.assertEqual(len(logs.records), 2)
        self.assertIn('original', logs.output[-1])

    async def test_no_deadlock_from_recursive_feed_or_stop(self):
        dp = self.dispatcher(error_policy='raise', workers=1)
        @dp.update()
        async def handler(event):
            with self.assertRaises(RuntimeError):
                await dp.feed_update(update())
            with self.assertRaises(RuntimeError):
                await dp.stop()
        await asyncio.wait_for(dp.feed_update(update()), 1)

    async def test_polling_stop_drains_work(self):
        dp = self.dispatcher(workers=1)
        started, release = asyncio.Event(), asyncio.Event()
        calls = 0
        async def get_updates(**kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                self.assertIsNone(kwargs['marker'])
                return {'updates': [update()], 'marker': 123}
            self.assertEqual(kwargs['marker'], 123)
            await asyncio.Event().wait()
        dp.bot.get_updates = get_updates
        @dp.update()
        async def handler(event):
            started.set()
            await release.wait()
        polling = asyncio.create_task(dp.run_polling())
        await asyncio.wait_for(started.wait(), 1)
        stopping = asyncio.create_task(dp.stop())
        await asyncio.sleep(0)
        release.set()
        await asyncio.wait_for(stopping, 1)
        await asyncio.wait_for(polling, 1)
        self.assertFalse(dp._workers)

    async def test_fsm_isolates_chats_bots_and_callbacks(self):
        storage = MemoryStorage()
        dp = self.dispatcher(storage=storage, bot_id=1)
        dp2 = self.dispatcher(storage=storage, bot_id=2)
        observed = []
        for dispatcher in (dp, dp2):
            @dispatcher.message()
            async def handler(message):
                observed.append(await message.get_state())
                await message.set_state(Form.name)
                await message.update_data(name='Alice')
            @dispatcher.callback()
            async def callback(event):
                observed.append(await event.get_state())
        await dp.feed_update(update(chat=1))
        await dp.feed_update(update(chat=2))
        await dp2.feed_update(update(chat=1))
        raw = update(chat=1)['message']
        await dp.feed_update({'update_type': 'message_callback', 'message': raw,
                             'callback': {'callback_id': '1', 'user': {'user_id': 10}}})
        self.assertEqual(observed, [None, None, None, 'Form:name'])
        self.assertEqual(await storage.get_data(StorageKey(1, 1, 10)), {'name': 'Alice'})

    async def test_state_filter_composition_without_sender(self):
        dp = self.dispatcher()
        seen = []
        @dp.message(Command('start'))
        async def begin(message):
            await message.set_state(Form.name)
        @dp.message(StateFilter(Form.name) & F.text.startswith('name:'))
        async def name(message):
            seen.append(message.text)
        await dp.feed_update(update(text='/start'))
        await dp.feed_update(update(text='name:Alice'))
        await dp.feed_update(update(user=None, text='name:channel'))
        self.assertEqual(seen, ['name:Alice'])

    async def test_enqueue_in_full_queue_handler_fails_instead_of_deadlocking(self):
        dp = self.dispatcher(workers=1, queue_size=1)
        @dp.update()
        async def handler(event):
            with self.assertRaisesRegex(RuntimeError, "полной очереди"):
                await dp.enqueue_update(update())
        await asyncio.wait_for(dp.feed_update(update()), 1)

    async def test_cancel_polling_drains_accepted_events(self):
        dp = self.dispatcher()
        started, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
        count = 0
        async def get_updates(**kwargs):
            nonlocal count
            count += 1
            if count == 1:
                return {'updates': [update()], 'marker': 1}
            await asyncio.Event().wait()
        dp.bot.get_updates = get_updates
        @dp.update()
        async def handler(event):
            started.set()
            await release.wait()
            finished.set()
        polling = asyncio.create_task(dp.run_polling())
        await asyncio.wait_for(started.wait(), 1)
        polling.cancel()
        await asyncio.sleep(0)
        self.assertFalse(polling.done())
        release.set()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(polling, 1)
        self.assertTrue(finished.is_set())
        self.assertFalse(dp._workers)

    async def test_mixed_event_types_use_the_same_chat_queue(self):
        dp = self.dispatcher(workers=3)
        seen = []
        @dp.update()
        async def handler(event):
            await asyncio.sleep(0)
            seen.append(event['update_type'])
        callback = {'update_type': 'message_callback', 'message': update()['message'],
                    'callback': {'callback_id': '1', 'user': {'user_id': 10}}}
        await dp.enqueue_update(update())
        await dp.enqueue_update(callback)
        await dp.enqueue_update({'update_type': 'bot_added', 'chat_id': 1})
        await asyncio.wait_for(dp.wait_idle(), 1)
        self.assertEqual(seen, ['message_created', 'message_callback', 'bot_added'])

    async def test_cancelled_producer_does_not_leak_capacity(self):
        dp = self.dispatcher(workers=1, queue_size=1)
        started, release = asyncio.Event(), asyncio.Event()
        @dp.update()
        async def handler(event):
            started.set()
            await release.wait()
        await dp.enqueue_update(update())
        await asyncio.wait_for(started.wait(), 1)
        producer = asyncio.create_task(dp.enqueue_update(update(2)))
        await asyncio.sleep(0)
        producer.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await producer
        release.set()
        await asyncio.wait_for(dp.wait_idle(), 1)
        await asyncio.wait_for(dp.feed_update(update()), 1)
        self.assertEqual(dp.pending_count, 0)

    async def test_callback_without_message_has_separate_fsm_scope(self):
        dp = self.dispatcher(bot_id=1)
        keys = []
        @dp.callback()
        async def callback(event):
            keys.append(event.storage_key())
            await event.set_state(Form.name)
        await dp.feed_update({'update_type': 'message_callback',
                             'callback': {'callback_id': '1', 'user': {'user_id': 10}}})
        self.assertEqual(keys, [StorageKey(1, None, 10)])
        self.assertEqual(await dp.storage.get_state(keys[0]), 'Form:name')

    def test_configuration_validation(self):
        for kwargs in ({'workers': 0}, {'max_tasks': 0}, {'queue_size': 0},
                       {'shutdown_timeout': 0}, {'error_policy': 'silent'}):
            with self.assertRaises(ValueError):
                self.dispatcher(**kwargs)


class FilterTests(unittest.IsolatedAsyncioTestCase):
    async def test_nested_fields_and_combinations(self):
        event = SimpleNamespace(text='hello world', sender=SimpleNamespace(id=5))
        filter_ = (F.sender.id == 5) & (F.text.startswith('hello') | F.text.contains('bye')) & ~(F.text == 'no')
        self.assertTrue(await check_filter(filter_, event))
        self.assertTrue((F.sender.id.in_([4, 5])).check(event))
        self.assertTrue((F.sender.id != 4).check(event))
        self.assertTrue((F.sender.id == 5).check({'sender': {'id': 5}}))
        self.assertFalse(F.sender.id.check(SimpleNamespace(sender=None)))
        self.assertFalse(F.text.contains('x').check(SimpleNamespace(text=None)))
        with self.assertRaises(TypeError):
            bool(F.text == 'x')

    async def test_short_circuit_supports_async_filters(self):
        right = AsyncMock(spec=[], return_value=True)
        self.assertFalse(await check_filter((F.text == 'no') & right, SimpleNamespace(text='yes')))
        right.assert_not_awaited()
        self.assertTrue(await check_filter((F.text == 'yes') | right, SimpleNamespace(text='yes')))
        right.assert_not_awaited()
        self.assertTrue(await check_filter((F.text == 'yes') & right, SimpleNamespace(text='yes')))
        right.assert_awaited_once()

    def test_command_boundaries_mentions_and_case(self):
        filter_ = Command('start', bot_username='MyBot', ignore_case=True)
        for text in ('/start', '/START arg', '/start@mybot arg'):
            self.assertTrue(filter_.check(SimpleNamespace(text=text)), text)
        for text in ('/starter', ' /start', '/start@other', '/start!', None):
            self.assertFalse(filter_.check(SimpleNamespace(text=text)), text)
        self.assertFalse(Command('start').check(SimpleNamespace(text='/start@other')))

    def test_text_prefix_handles_message_callback_and_none(self):
        filter_ = TextStartsFilter('hello')
        self.assertTrue(filter_.check(SimpleNamespace(text='hello world')))
        self.assertTrue(filter_.check(SimpleNamespace(payload='hello:1')))
        self.assertFalse(filter_.check(SimpleNamespace(payload=None)))


class MemoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_ttl_and_data_copy(self):
        storage, key = MemoryStorage(ttl=10), StorageKey(1, 2, 3)
        with patch('maxbot.fsm.time.monotonic', return_value=0):
            await storage.set_state(key, Form.name)
            data = {'items': [1]}
            await storage.update_data(key, nested=data)
            data['items'].append(2)
        with patch('maxbot.fsm.time.monotonic', return_value=9):
            result = await storage.get_data(key)
            self.assertEqual(result, {'nested': {'items': [1]}})
            result['nested']['items'].append(3)
            self.assertEqual((await storage.get_data(key))['nested']['items'], [1])
        with patch('maxbot.fsm.time.monotonic', return_value=10):
            self.assertIsNone(await storage.get_state(key))
            self.assertEqual(await storage.get_data(key), {})
        self.assertFalse(storage._records)

    async def test_writes_refresh_ttl_reads_do_not(self):
        storage, key = MemoryStorage(ttl=10), StorageKey(1, 2, 3)
        with patch('maxbot.fsm.time.monotonic', return_value=0):
            await storage.set_state(key, Form.name)
        with patch('maxbot.fsm.time.monotonic', return_value=8):
            await storage.update_data(key, value=1)
        with patch('maxbot.fsm.time.monotonic', return_value=17):
            self.assertEqual(await storage.get_state(key), 'Form:name')
        with patch('maxbot.fsm.time.monotonic', return_value=18):
            self.assertIsNone(await storage.get_state(key))

    async def test_ttl_sweep_does_not_expire_refreshed_records(self):
        storage = MemoryStorage(ttl=10)
        first, second = StorageKey(1, 2, 3), StorageKey(1, 2, 4)
        with patch('maxbot.fsm.time.monotonic', return_value=0):
            await storage.set_state(first, 'old')
            await storage.set_state(second, 'expired')
        with patch('maxbot.fsm.time.monotonic', return_value=5):
            await storage.set_state(first, 'refreshed')
        with patch('maxbot.fsm.time.monotonic', return_value=10):
            storage.purge_expired()
            self.assertEqual(await storage.get_state(first), 'refreshed')
            self.assertNotIn(second, storage._records)
        with patch('maxbot.fsm.time.monotonic', return_value=11):
            for n in range(300):
                await storage.update_data(first, n=n)
            self.assertLessEqual(len(storage._expirations), 102)

    async def test_reset_state_none_and_concurrent_updates(self):
        storage, key = MemoryStorage(), StorageKey(1, 2, 3)
        await storage.set_state(key, Form.name)
        await asyncio.gather(*(storage.update_data(key, **{str(n): n}) for n in range(20)))
        self.assertEqual(len(await storage.get_data(key)), 20)
        await storage.set_state(key, None)
        self.assertIsNone(await storage.get_state(key))
        self.assertEqual(len(await storage.get_data(key)), 20)
        await storage.reset_state(key)
        self.assertEqual(await storage.get_data(key), {})
        await storage.update_data(key, value=1)
        await storage.close()
        self.assertFalse(storage._records)


if __name__ == '__main__':
    unittest.main()
