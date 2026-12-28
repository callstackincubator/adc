import os
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from clients import cli
from clients.api import CloudClient, CloudError
from clients.hdc import connect_hdc
from clients.relay import AdbRelay


class OpenHarmonyClient(IsolatedAsyncioTestCase):
    async def test_hdc_run_scopes_and_disconnects_on_error(self):
        client = AsyncMock()
        lease = {"id": "l", "platform": "harmonyos", "status": "active", "api_level": 26, "os_version": "7.0"}
        client.provision.return_value = lease
        client.wait_active.return_value = lease
        parser = cli.parser()
        args = parser.parse_args(["run", "--platform", "harmonyos", "--", "test"])
        with patch.object(cli, "connect_hdc") as connect, patch.object(cli, "disconnect_hdc") as disconnect, \
                patch.object(cli, "run_local_command", return_value=8) as run, patch.dict(os.environ, {}, clear=True):
            result = await cli.run_command(client, args)
        self.assertEqual(result, 8)
        self.assertEqual(client.provision.await_args.kwargs["platform"], "harmonyos")
        environment = run.await_args.args[1]
        self.assertNotIn("ANDROID_SERIAL", environment)
        target = environment["HDC_TARGET"]
        self.assertTrue(target.startswith("127.0.0.1:"))
        connect.assert_awaited_once_with(target)
        disconnect.assert_awaited_once_with(target)
        client.release.assert_awaited_once_with("l")

    async def test_explicit_huawei_image_and_wrong_profile_release(self):
        client = AsyncMock()
        parser = cli.parser()
        args = parser.parse_args(["provision", "--platform", "harmonyos", "--api-level", "22"])
        lease = {"id": "test", "platform": "harmonyos", "api_level": 22, "os_version": "6.0"}
        client.provision.return_value = lease
        result = await cli.provision(client, args)
        self.assertEqual(result, lease)
        self.assertEqual(client.provision.await_args.kwargs["api_level"], 22)
        self.assertEqual(client.provision.await_args.args[0], "Huawei HarmonyOS NEXT phone")
        client.provision.return_value = {**lease, "api_level": 26, "os_version": "7.0"}
        with self.assertRaisesRegex(CloudError, "different HarmonyOS image"):
            await cli.provision(client, args)
        client.release.assert_awaited_once_with("test")

    async def test_hdc_checks_assigned_serial(self):
        with patch("clients.hdc.hdc", side_effect=["", "other", "127.0.0.1:42"]) as hdc:
            await connect_hdc("127.0.0.1:42")
        self.assertEqual(hdc.await_count, 3)

    async def test_gpu_and_burst_rejected_before_booking(self):
        parser = cli.parser()
        client = AsyncMock()
        for option in (["--adb-burst"], ["--performance-class", "gpu-accelerated"]):
            args = parser.parse_args(["run", "--platform", "harmonyos", *option, "--", "true"])
            with self.assertRaises(CloudError):
                await cli.provision(client, args)
        client.provision.assert_not_awaited()

    async def test_hdc_endpoint_and_mcp_command(self):
        client = CloudClient("https://example.test", "key")
        try:
            self.assertEqual(client.websocket_url("l", "hdc"), "wss://example.test/v2/leases/l/hdc")
            relay = AdbRelay(client, "l", 1234, protocol="hdc")
            self.assertEqual(relay.instructions()["command"], "hdc tconn 127.0.0.1:1234")
        finally:
            await client.close()
