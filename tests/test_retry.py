import asyncio
import json
import os
import time
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

import httpx

from clients import api, connections
from clients.api import ApiError, CloudClient, CloudError
from clients.relay import AdbRelay


ACTIVE = {"id": "l", "name": "Phone", "status": "active"}
OFFLINE = httpx.ConnectError("offline")


class LeaseClient(IsolatedAsyncioTestCase):
    def setUp(self):
        self.requests = []
        self.answers = []
        self.client = self.new_client()

    def new_client(self):
        transport = httpx.MockTransport(self.handle)
        client = CloudClient("https://adc.example", "key", transport)
        self.addAsyncCleanup(client.close)
        return client

    def handle(self, request):
        """Give the next answer, and repeat the last one: an exception, a status or a lease."""
        self.requests.append(request)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, int):
            return httpx.Response(answer, json={"detail": "injected"})
        return httpx.Response(200, json=answer)


class WatchTests(LeaseClient):
    def setUp(self):
        super().setUp()
        self.now = 0
        self.delays = []
        self.enterContext(patch("asyncio.sleep", self.sleep))
        self.enterContext(patch.object(api, "time", Mock(monotonic=lambda: self.now)))

    async def sleep(self, seconds):
        self.delays.append(seconds)
        self.now += seconds

    async def watch(self, *answers):
        self.answers = list(answers)
        stopped = asyncio.Event()
        self.reattach = AsyncMock()
        await connections.watch_lease(self.client, "l", stopped, self.reattach)
        self.assertTrue(stopped.is_set())

    async def test_one_failure_then_success(self):
        with self.assertLogs("clients") as logs:
            await self.watch(ACTIVE, httpx.ReadTimeout(""), ACTIVE, ACTIVE, {"status": "released"})
        self.assertEqual(self.delays, [1, 1, 1, 1])
        self.assertEqual(self.reattach.await_count, 3)
        failed, recovered = logs.output
        self.assertIn("Lease check failed, retrying: ReadTimeout", failed)
        self.assertIn("Lease check recovered after 1 seconds", recovered)

    async def test_several_failures_slow_down_and_log_once(self):
        failures = [OFFLINE, 502, 503, 429, OFFLINE, 500, OFFLINE]
        with self.assertLogs("clients") as logs:
            await self.watch(*failures, ACTIVE, OFFLINE, ACTIVE, {"status": "released"})
        self.assertEqual(self.delays, [1, 2, 4, 8, 10, 10, 10, 1, 1, 1])
        self.assertEqual(len(logs.output), 4)

    async def test_ended_lease_stops_at_once(self):
        with self.assertNoLogs("clients"):
            await self.watch({"status": "released"})
        self.assertEqual(len(self.requests), 1)
        self.reattach.assert_not_awaited()

    async def test_final_status_stops_at_once(self):
        for status in (401, 403, 404):
            self.requests.clear()
            with self.assertLogs("clients") as logs:
                await self.watch(status)
            self.assertEqual(len(self.requests), 1)
            self.assertIn(f"Lease monitoring stopped: API {status}", logs.output[0])
        self.assertEqual(self.delays, [])

    async def test_final_status_after_an_outage_stops(self):
        with self.assertLogs("clients"):
            await self.watch(OFFLINE, OFFLINE, 404)
        self.assertEqual(self.delays, [1, 2])

    async def test_gives_up_after_the_offline_limit(self):
        with self.assertLogs("clients") as logs:
            await self.watch(OFFLINE)
        self.assertEqual(self.now, connections.OFFLINE_LIMIT_SECONDS)
        self.assertEqual(len(logs.output), 2)
        self.assertIn("still failing after 3600 seconds", logs.output[1])

    async def test_wait_active_survives_failures(self):
        self.answers = [{"id": "l", "status": "queued"}, OFFLINE, 502, ACTIVE]
        with self.assertLogs("clients"):
            lease = await self.client.wait_active({"id": "l", "status": "queued"})
        self.assertEqual(lease, ACTIVE)
        self.assertEqual({r.method for r in self.requests}, {"GET"})

    async def test_wait_active_keeps_its_timeout_and_final_errors(self):
        self.answers = [OFFLINE]
        with self.assertLogs("clients"), self.assertRaisesRegex(CloudError, "still failing"):
            await self.client.wait_active({"id": "l", "status": "queued"}, 60)
        self.assertEqual(self.now, 60)
        self.answers = [404]
        with self.assertRaises(ApiError) as raised:
            await self.client.wait_active({"id": "l", "status": "queued"})
        self.assertEqual(raised.exception.status, 404)

    async def test_booking_is_never_repeated(self):
        for answer in (OFFLINE, 502):
            self.requests.clear()
            self.answers = [answer]
            with self.assertRaises((httpx.ConnectError, ApiError)):
                await self.client.provision("Phone", "ci")
            self.assertEqual(len(self.requests), 1)


class ConnectionTests(LeaseClient):
    def setUp(self):
        super().setUp()
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, ADC_STATE_DIR=directory))
        self.enterContext(patch.object(CloudClient, "from_env", self.new_client))
        self.enterContext(patch.object(AdbRelay, "publish_label"))
        self.connect_adb = self.enterContext(patch.object(connections, "connect_adb"))
        self.connect_hdc = self.enterContext(patch.object(connections, "connect_hdc"))
        self.adb = self.enterContext(patch.object(connections, "adb"))
        self.enterContext(patch.object(connections, "disconnect_hdc"))
        self.path = connections.connection_path(self.client, "l")

    async def until(self, condition):
        async with asyncio.timeout(5):
            while not condition():
                await asyncio.sleep(0.01)

    async def test_disconnect_interrupts_a_waiting_retry(self):
        self.answers = [ACTIVE, ACTIVE, OFFLINE]
        with patch.object(api, "FIRST_RETRY_SECONDS", 60), self.assertLogs("clients"):
            serving = asyncio.create_task(connections.serve_connection("l", 0, self.path, "token", False))
            await self.until(lambda: len(self.requests) == 3 and self.path.exists())
            serial = json.loads(self.path.read_text())["serial"]
            started = time.monotonic()
            disconnected = await connections.disconnect_device(self.client, "l")
            await serving
        self.assertTrue(disconnected)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(len(self.requests), 3)
        self.adb.assert_awaited_once_with("disconnect", serial)
        self.assertFalse(self.path.exists())

    async def test_only_a_dropped_hdc_target_is_attached_again(self):
        for platform, attach, count in [("harmonyos", self.connect_hdc, 2), ("android", self.connect_adb, 1)]:
            self.requests.clear()
            lease = ACTIVE | {"platform": platform}
            self.answers = [lease, lease, lease, {"status": "released"}]
            # The second attach fails, which must not end the session.
            attach.side_effect = [None, CloudError("HDC command failed")]
            await connections.serve_connection("l", 0, self.path, "token", False)
            self.assertEqual(attach.await_count, count)
            self.assertEqual(len(self.requests), 4)


class RelayTests(IsolatedAsyncioTestCase):
    async def test_failures_in_a_row_log_once(self):
        # Nothing listens on port 1, so every WebSocket fails.
        client = CloudClient("http://127.0.0.1:1", "key")
        self.addAsyncCleanup(client.close)
        with self.assertLogs("clients.relay") as logs:
            async with AdbRelay(client, "l") as relay:
                for _ in range(2):
                    reader, writer = await asyncio.open_connection("127.0.0.1", relay.port)
                    self.assertEqual(await reader.read(), b"")
                    writer.close()
        self.assertEqual(len(logs.output), 1)
