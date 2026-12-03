import asyncio
import unittest

from maxbot.fsm import RedisStorage, StorageKey, State, StatesGroup

try:
    from fakeredis.aioredis import FakeRedis
except ImportError:
    FakeRedis = None


class Form(StatesGroup):
    name = State()


@unittest.skipIf(FakeRedis is None, 'Install umaxbot[test] to run Redis storage tests')
class RedisTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = FakeRedis()
        self.storage = RedisStorage(self.client, ttl=60)
        self.key = StorageKey(1, 2, 3)

    async def asyncTearDown(self):
        await self.client.aclose()

    async def test_state_data_reset_and_isolation(self):
        await self.storage.set_state(self.key, Form.name)
        await self.storage.update_data(self.key, profile={'name': 'Алиса'}, count=1)
        self.assertEqual(await self.storage.get_state(self.key), 'Form:name')
        self.assertEqual(await self.storage.get_data(self.key), {'profile': {'name': 'Алиса'}, 'count': 1})
        self.assertEqual(await self.storage.get_data(StorageKey(1, 4, 3)), {})
        self.assertIsNone(await self.storage.get_state(StorageKey(2, 2, 3)))
        await self.storage.set_state(self.key, None)
        self.assertIsNone(await self.storage.get_state(self.key))
        self.assertEqual((await self.storage.get_data(self.key))['count'], 1)
        await self.storage.reset_state(self.key)
        self.assertEqual(await self.storage.get_data(self.key), {})

    async def test_concurrent_updates_keep_all_fields_and_state(self):
        await self.storage.set_state(self.key, 'active')
        await asyncio.gather(*(self.storage.update_data(self.key, **{str(n): n}) for n in range(50)))
        self.assertEqual(await self.storage.get_data(self.key), {str(n): n for n in range(50)})
        self.assertEqual(await self.storage.get_state(self.key), 'active')
        # A new adapter over the same Redis sees the persisted state.
        other = RedisStorage(self.client)
        self.assertEqual(await other.get_state(self.key), 'active')

    async def test_ttl_refresh_and_expiration(self):
        await self.storage.set_state(self.key, 'active')
        raw_key = self.storage._key(self.key)
        self.assertGreater(await self.client.pttl(raw_key), 59000)
        await self.client.pexpire(raw_key, 5000)
        await self.storage.get_state(self.key)
        self.assertLessEqual(await self.client.pttl(raw_key), 5000)
        await self.storage.update_data(self.key, value=1)
        self.assertGreater(await self.client.pttl(raw_key), 59000)
        await self.client.pexpire(raw_key, 1)
        await asyncio.sleep(0.02)
        self.assertIsNone(await self.storage.get_state(self.key))
        self.assertEqual(await self.storage.get_data(self.key), {})

    async def test_json_failure_does_not_partially_write(self):
        await self.storage.update_data(self.key, existing=1)
        with self.assertRaises(TypeError):
            await self.storage.update_data(self.key, good=2, bad=object())
        self.assertEqual(await self.storage.get_data(self.key), {'existing': 1})

    async def test_decoded_responses_and_no_ttl(self):
        client = FakeRedis(decode_responses=True)
        try:
            storage = RedisStorage(client)
            await storage.set_state(self.key, 'ready')
            await storage.update_data(self.key, value='тест')
            self.assertEqual(await storage.get_state(self.key), 'ready')
            self.assertEqual(await storage.get_data(self.key), {'value': 'тест'})
            self.assertEqual(await client.pttl(storage._key(self.key)), -1)
        finally:
            await client.aclose()

    async def test_injected_client_is_not_closed(self):
        await self.storage.close()
        self.assertTrue(await self.client.ping())


if __name__ == '__main__':
    unittest.main()
