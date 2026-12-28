import asyncio
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

import httpx

from clients import cli
from clients.api import CloudClient, CloudError


GPU = ["--performance-class", "gpu-accelerated"]
OFFER = {
    "performance_class": "gpu-accelerated", "form_factor": "phone", "architecture": "arm64",
    "api_level": 35, "width": 720, "height": 1600, "dpi": 320,
    "micro_usd_per_minute": 21380,
}


class BookingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.parser = cli.parser()
        self.requests = []
        self.offers = [OFFER]
        self.lease = {"id": "test", "status": "queued", "performance_class": "gpu-accelerated"}
        self.status = 202
        self.stderr = io.StringIO()
        self.stdout = io.StringIO()
        self.enterContext(redirect_stderr(self.stderr))
        self.enterContext(redirect_stdout(self.stdout))
        transport = httpx.MockTransport(self.handle)
        self.client = CloudClient("https://adc.example", "key", transport)
        factory = patch.object(CloudClient, "from_env", return_value=self.client)
        self.enterContext(factory)
        self.addAsyncCleanup(self.client.close)

    def handle(self, request):
        self.assertEqual(request.headers["Authorization"], "Bearer key")
        self.requests.append(request)
        if request.method == "DELETE":
            return httpx.Response(200, json={"status": "released"})
        if request.url.path == "/v1/device-options":
            return httpx.Response(200, json={"performance_classes": self.offers})
        self.assertEqual(request.url.path, "/v2/leases")
        self.assertEqual(request.method, "POST")
        return httpx.Response(self.status, json=self.lease)

    async def test_provision_pins_live_quote_and_keeps_stdout_json(self):
        args = self.parser.parse_args(["provision", *GPU, "--idempotency-key", "job"])
        await cli.execute(args)
        discovery, post = self.requests
        self.assertEqual(discovery.method, "GET")
        body = json.loads(post.content)
        self.assertEqual(body["idempotency_key"], "job")
        self.assertEqual(body["expected_rate_micro_usd_per_minute"], 21380)
        self.assertEqual(body["performance_class"], "gpu-accelerated")
        self.assertNotIn("max_duration_seconds", body)
        output = self.stdout.getvalue()
        decoded = json.loads(output)
        self.assertEqual(decoded, self.lease)
        message = self.stderr.getvalue()
        self.assertIn("$0.021380", message)
        self.assertIn("billed until release", message)

    async def test_standard_skips_discovery_and_omits_gpu_fields(self):
        args = self.parser.parse_args(["provision", "--performance-class", "standard"])
        self.lease.pop("performance_class")
        await cli.execute(args)
        post, = self.requests
        body = json.loads(post.content)
        fields = set(body)
        self.assertEqual(fields, {"name", "purpose", "idempotency_key"})

    async def test_free_offer_books_at_zero(self):
        self.offers = [OFFER | {"micro_usd_per_minute": 0}]
        args = self.parser.parse_args(["provision", *GPU])
        await cli.execute(args)
        _, post = self.requests
        body = json.loads(post.content)
        self.assertEqual(body["expected_rate_micro_usd_per_minute"], 0)
        self.assertIn("$0.000000", self.stderr.getvalue())

    async def test_missing_or_unpriced_offer_does_not_book(self):
        args = self.parser.parse_args(["provision", *GPU])
        unpriced = [[OFFER | {"micro_usd_per_minute": rate}] for rate in (None, -1, False, "0")]
        for offers in ([], [OFFER, OFFER], *unpriced):
            self.offers = offers
            with self.assertRaises(CloudError):
                await cli.provision(self.client, args)
        methods = [r.method for r in self.requests]
        self.assertEqual(methods, ["GET"] * 6)

    async def test_bad_profile_or_deadline_does_not_book(self):
        for option in (["--architecture", "amd64"], ["--form-factor", "tv"],
                       ["--max-duration-seconds", "0"], ["--max-duration-seconds", "-1"]):
            args = self.parser.parse_args(["provision", *GPU, *option])
            with self.assertRaises(CloudError):
                await cli.provision(self.client, args)
        for request in self.requests:
            self.assertEqual(request.method, "GET")

    async def test_changed_price_fails_without_retry(self):
        self.lease = {"detail": "Price changed"}
        self.status = 409
        args = self.parser.parse_args(["run", *GPU, "--", "true"])
        with self.assertRaisesRegex(CloudError, "409"):
            await cli.run_command(self.client, args)
        methods = [r.method for r in self.requests]
        self.assertEqual(methods, ["GET", "POST"])

    async def test_run_releases_after_timeout_and_preserves_lease_duration(self):
        args = self.parser.parse_args(["run", *GPU, "--timeout", "0", "--max-duration-seconds", "86400", "--", "true"])
        with self.assertRaisesRegex(CloudError, "timed out"):
            await cli.run_command(self.client, args)
        _, post, release = self.requests
        body = json.loads(post.content)
        self.assertEqual(body["max_duration_seconds"], 86400)
        self.assertEqual(release.method, "DELETE")
        self.assertEqual(release.url.path, "/v2/leases/test")

    async def test_unexpected_standard_lease_is_released(self):
        self.lease.pop("performance_class")
        args = self.parser.parse_args(["provision", *GPU])
        with self.assertRaisesRegex(CloudError, "different performance class"):
            await cli.execute(args)
        self.assertEqual(self.requests[-1].method, "DELETE")

    async def test_cancel_during_quote_never_books(self):
        started = asyncio.Event()
        waiting = asyncio.Event()

        async def quote():
            started.set()
            await waiting.wait()
            return OFFER

        self.client.gpu_offer = quote
        args = self.parser.parse_args(["run", *GPU, "--", "true"])
        booking = cli.run_command(self.client, args)
        task = asyncio.create_task(booking)
        await started.wait()
        task.cancel()
        waiting.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.requests, [])

    async def test_cancel_during_booking_releases_the_created_lease(self):
        started = asyncio.Event()
        waiting = asyncio.Event()

        async def book(*args, **kwargs):
            started.set()
            await waiting.wait()
            return self.lease

        self.client.provision = book
        args = self.parser.parse_args(["run", *GPU, "--", "true"])
        booking = cli.run_command(self.client, args)
        task = asyncio.create_task(booking)
        await started.wait()
        task.cancel()
        waiting.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        methods = [r.method for r in self.requests]
        self.assertEqual(methods, ["GET", "DELETE"])

    def test_wait_defaults_are_independent_of_the_lease_limit(self):
        for flags, seconds in [([], 600), (GPU, 1800), ([*GPU, "--timeout", "150"], 150)]:
            args = self.parser.parse_args(["provision", "--max-duration-seconds", "900", *flags])
            timeout = cli.provision_timeout(args)
            self.assertEqual(timeout, seconds)
