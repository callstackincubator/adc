import asyncio
import json
import os
import time
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock, patch

import httpx
from websockets.asyncio.server import serve

from clients import api, connections
from clients.api import ApiError, CloudClient, CloudError
from clients.relay import AdbRelay


ACTIVE = {"id": "l", "name": "Phone", "status": "active"}
QUEUED = {"id": "l", "status": "queued"}
OFFLINE = httpx.ConnectError("offline")


class LeaseClient(IsolatedAsyncioTestCase):
    def setUp(self):
        self.requests = []
        self.answers = []
        self.latency = 0
        self.url = "https://adc.example"
        self.client = self.new_client()

    def new_client(self):
        transport = httpx.MockTransport(self.handle)
        client = CloudClient(self.url, "key", transport)
        self.addAsyncCleanup(client.close)
        return client

    async def handle(self, request):
        """Give the next answer, and repeat the last one: an exception, a status or a lease."""
        self.requests.append(request)
        if self.latency:
            await asyncio.sleep(self.latency)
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
        self.online = Mock()
        await connections.watch_lease(self.client, "l", stopped, self.online)
        self.assertTrue(stopped.is_set())

    async def test_one_failure_then_success(self):
        with self.assertLogs("clients") as logs:
            await self.watch(ACTIVE, httpx.ReadTimeout(""), ACTIVE, ACTIVE, {"status": "released"})
        self.assertEqual(self.delays, [1, 1, 1, 1])
        self.assertEqual(self.online.set.call_count, 3)
        failed, recovered = logs.output
        self.assertIn("Lease check failed, retrying: ReadTimeout", failed)
        self.assertIn("Lease check recovered after 1 seconds", recovered)

    async def test_several_failures_slow_down_and_log_once(self):
        failures = [OFFLINE, 502, 503, 429, {}, 500, []]
        with self.assertLogs("clients") as logs:
            await self.watch(*failures, ACTIVE, OFFLINE, ACTIVE, {"status": "released"})
        self.assertEqual(self.delays, [1, 2, 4, 8, 10, 10, 10, 1, 1, 1])
        self.assertEqual(len(logs.output), 4)

    async def test_ended_lease_stops_at_once(self):
        with self.assertNoLogs("clients"):
            await self.watch({"status": "released"})
        self.assertEqual(len(self.requests), 1)
        self.online.set.assert_not_called()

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
        self.answers = [QUEUED, OFFLINE, 502, ACTIVE]
        with self.assertLogs("clients"):
            lease = await self.client.wait_active(QUEUED)
        self.assertEqual(lease, ACTIVE)
        self.assertEqual({r.method for r in self.requests}, {"GET"})

    async def test_wait_active_stops_at_a_final_status(self):
        self.answers = [404]
        with self.assertRaises(ApiError) as raised:
            await self.client.wait_active(QUEUED)
        self.assertEqual(raised.exception.status, 404)

    async def test_booking_is_never_repeated(self):
        for answer in (OFFLINE, 502):
            self.requests.clear()
            self.answers = [answer]
            with self.assertRaises((httpx.ConnectError, ApiError)):
                await self.client.provision("Phone", "ci")
            self.assertEqual(len(self.requests), 1)


class DeadlineTests(LeaseClient):
    async def test_wait_active_keeps_its_timeout(self):
        self.enterContext(patch.object(api.logging.getLogger("clients.api"), "warning"))
        # The first request starts after a second. The phone would only be active after the deadline.
        for answers, latency in [([ACTIVE], 1), ([502, ACTIVE], 0.1), ([OFFLINE], 0)]:
            self.answers = answers
            self.latency = latency
            started = time.monotonic()
            with self.assertRaisesRegex(CloudError, "provisioning timed out"):
                await self.client.wait_active(QUEUED, 1.2)
            self.assertLess(time.monotonic() - started, 1.6)


class Service:
    """The WebSocket side of a phone. It greets each connection and echoes, or closes it with a code."""

    def __init__(self):
        self.websockets = set()
        self.close_code = None

    async def handle(self, websocket):
        if self.close_code is not None:
            await websocket.close(self.close_code)
            return
        self.websockets.add(websocket)
        try:
            await websocket.send(b"hello")
            await websocket.wait_closed()
        finally:
            self.websockets.discard(websocket)

    def drop(self):
        for websocket in self.websockets:
            websocket.transport.abort()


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

    async def test_dropped_hdc_target_is_attached_again(self):
        service = Service()
        serials = []
        streams = []
        failing = asyncio.Event()

        async def attach(serial):
            serials.append(serial)
            if len(serials) == 2:
                await failing.wait()
                raise CloudError("HDC did not register the leased HDC target")
            host, port = serial.split(":")
            reader, writer = await asyncio.open_connection(host, port)
            streams.append(writer)
            self.assertEqual(await reader.readexactly(5), b"hello")

        self.connect_hdc.side_effect = attach
        self.answers = [ACTIVE | {"platform": "harmonyos"}]
        async with serve(service.handle, "127.0.0.1", 0) as server:
            self.url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            self.path = connections.connection_path(self.new_client(), "l")
            serving = asyncio.create_task(connections.serve_connection("l", 0, self.path, "token", False))
            # Two checks before the session starts and two while the target is healthy.
            await self.until(lambda: len(self.requests) == 4)
            self.assertEqual(len(serials), 1)
            with self.assertLogs("clients"):
                service.drop()
                await self.until(lambda: len(serials) == 2)
                # The lease is still checked while hdc is busy.
                checks = len(self.requests)
                await self.until(lambda: len(self.requests) == checks + 2)
                self.assertEqual(len(serials), 2)
                failing.set()
                await self.until(lambda: len(serials) == 3 and service.websockets)
            await connections.disconnect_device(self.new_client(), "l")
            await serving
        self.assertEqual(len(set(serials)), 1)
        for writer in streams:
            writer.close()

    async def test_adb_is_left_to_reconnect_by_itself(self):
        self.answers = [ACTIVE, ACTIVE, ACTIVE, {"status": "released"}]
        await connections.serve_connection("l", 0, self.path, "token", False)
        self.assertEqual(self.connect_adb.await_count, 1)


class RelayTests(IsolatedAsyncioTestCase):
    async def connect(self, relay):
        """Connect like adb, and return what arrives before the relay hangs up or the device answers."""
        reader, writer = await asyncio.open_connection("127.0.0.1", relay.port)
        try:
            return await reader.read(5)
        finally:
            writer.close()

    async def test_failures_in_a_row_are_slow_and_log_once(self):
        service = Service()
        async with serve(service.handle, "127.0.0.1", 0) as server:
            client = CloudClient(f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}", "key")
            self.addAsyncCleanup(client.close)
            async with AdbRelay(client, "l") as relay:
                with self.assertLogs("clients.relay") as logs:
                    # The service accepts the connection and then closes it, with an error or cleanly.
                    for service.close_code in (1011, 1000):
                        started = time.monotonic()
                        self.assertEqual(await self.connect(relay), b"")
                        self.assertGreater(time.monotonic() - started, 0.9)
                    with patch.object(client, "websocket_url", return_value="ws://127.0.0.1:1"):
                        self.assertEqual(await self.connect(relay), b"")
                    service.close_code = None
                    self.assertEqual(await self.connect(relay), b"hello")
                with self.assertNoLogs("clients.relay"):
                    # A local disconnect is not a failure.
                    self.assertEqual(await self.connect(relay), b"hello")
                    while relay.tasks:
                        await asyncio.sleep(0.01)
        failed, recovered = logs.output
        self.assertIn("ADB relay disconnected, retrying", failed)
        self.assertIn("ADB relay reconnected", recovered)
