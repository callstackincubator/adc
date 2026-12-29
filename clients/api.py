import asyncio
import logging
import os
import time
import uuid
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

import httpx

from clients.credentials import CredentialError, load_credentials


DEFAULT_API_URL = "https://api.agentdevicecloud.xyz"
FormFactor = Literal["phone", "tv"]
Architecture = Literal["arm64", "amd64"]
GPU_CLASS = "gpu-accelerated"
FIRST_RETRY_SECONDS = 1
MAX_RETRY_SECONDS = 10


class CloudError(RuntimeError):
    pass


class ApiError(CloudError):
    def __init__(self, status: int, detail):
        super().__init__(f"API {status}: {detail}")
        self.status = status


def is_temporary(error: Exception) -> bool:
    if isinstance(error, ApiError):
        return error.status >= 500 or error.status in {408, 429}
    # No answer at all, or one that isn't JSON and so didn't come from the API.
    return isinstance(error, (httpx.HTTPError, OSError, ValueError))


def normalize_api_url(value: str, setting="ADC_API_URL") -> str:
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise CloudError(f"{setting} must be an HTTP(S) URL")
    if parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise CloudError("Use HTTPS for remote API connections")
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment or parsed.username is not None:
        raise CloudError(f"{setting} must contain only the origin")
    try:
        port = parsed.port
    except ValueError as error:
        raise CloudError(f"{setting} has an invalid port") from error
    host = parsed.hostname
    if ":" in host:
        host = f"[{host}]"
    if port is not None and (parsed.scheme, port) not in {("https", 443), ("http", 80)}:
        return f"{parsed.scheme}://{host}:{port}"
    return f"{parsed.scheme}://{host}"


def configured_api_url() -> str:
    value = os.environ.get("ADC_API_URL") or DEFAULT_API_URL
    return normalize_api_url(value)


class CloudClient:
    def __init__(self, base_url: str, api_key: str, transport=None, *, saved_login=False):
        self.base_url = normalize_api_url(base_url)
        self.api_key = api_key
        self.saved_login = saved_login
        headers = {"Authorization": f"Bearer {api_key}"}
        self.http = httpx.AsyncClient(base_url=self.base_url, headers=headers, timeout=30, transport=transport)

    @classmethod
    def from_env(cls):
        base_url = configured_api_url()
        api_key = os.environ.get("ADC_API_KEY", "")
        if api_key:
            return cls(base_url, api_key)
        try:
            credentials = load_credentials(base_url)
        except CredentialError as error:
            message = str(error)
            raise CloudError(message) from error
        if credentials is None:
            raise CloudError("Run adc login or set ADC_API_KEY first")
        return cls(base_url, credentials.api_key, saved_login=True)

    async def close(self):
        await self.http.aclose()

    async def request(self, method: str, path: str, body=None):
        response = await self.http.request(method, path, json=body)
        if response.is_error:
            try:
                payload = response.json()
                detail = payload.get("detail", payload)
            except (ValueError, AttributeError):
                detail = response.reason_phrase
            if response.status_code == 401 and self.saved_login:
                detail = f"{detail}\nRun adc login --switch to reconnect or choose another account."
            raise ApiError(response.status_code, detail)
        return response.json()

    async def gpu_offer(self):
        options = await self.request("GET", "/v1/device-options")
        profiles = options.get("performance_classes", [])
        if not isinstance(profiles, list):
            raise CloudError("Invalid performance classes in adc device-options")
        offers = [p for p in profiles if isinstance(p, dict) and p.get("performance_class") == GPU_CLASS]
        if len(offers) != 1:
            raise CloudError("GPU phones are unavailable for this workspace. Check adc device-options.")
        offer = offers[0]
        if offer.get("form_factor") != "phone":
            raise CloudError("Expected a GPU phone in adc device-options")
        rate = offer.get("micro_usd_per_minute")
        # Zero is a price: an organization can have GPU phones for free.
        if type(rate) is not int or rate < 0:
            raise CloudError("GPU pricing is unavailable. Try again before booking.")
        return offer

    async def provision(
        self, name: str, purpose: str, idempotency_key: str | None = None,
        *, platform: Literal["android", "harmonyos"] | None = None, api_level: int | None = None, width: int | None = None,
        height: int | None = None, dpi: int | None = None,
        form_factor: FormFactor | None = None, architecture: Architecture | None = None,
        performance_class: Literal["standard", "gpu-accelerated"] | None = None,
        max_duration_seconds: int | None = None, expected_rate_micro_usd_per_minute: int | None = None,
    ):
        if idempotency_key is None:
            identifier = uuid.uuid4()
            idempotency_key = str(identifier)
        body = {"name": name, "purpose": purpose, "idempotency_key": idempotency_key}
        device_options = {
            "platform": platform,
            "form_factor": form_factor, "api_level": api_level, "width": width, "height": height, "dpi": dpi,
            "architecture": architecture, "performance_class": performance_class,
            "max_duration_seconds": max_duration_seconds,
            "expected_rate_micro_usd_per_minute": expected_rate_micro_usd_per_minute,
        }
        for key, value in device_options.items():
            if value is not None:
                body[key] = value
        return await self.request("POST", "/v2/leases", body)

    async def release(self, lease_id: str):
        return await self.request("DELETE", f"/v2/leases/{lease_id}")

    async def read_lease(self, lease_id: str, patience_seconds: float):
        """Get a lease, and keep asking for up to patience_seconds while the API can't be reached."""
        logger = logging.getLogger(__name__)
        failing_since = None
        delay = FIRST_RETRY_SECONDS
        while True:
            try:
                lease = await self.request("GET", f"/v2/leases/{lease_id}")
                if not isinstance(lease, dict) or "status" not in lease:
                    raise ValueError("The API returned no lease")
            except Exception as error:
                if not is_temporary(error):
                    raise
                now = time.monotonic()
                if failing_since is None:
                    failing_since = now
                    logger.warning("Lease check failed, retrying: %r", error)
                elapsed = now - failing_since
                remaining = patience_seconds - elapsed
                if remaining <= 0:
                    raise CloudError(f"Lease check still failing after {elapsed:.0f} seconds: {error!r}") from error
                await asyncio.sleep(min(delay, remaining))
                delay = min(delay * 2, MAX_RETRY_SECONDS)
            else:
                if failing_since is not None:
                    logger.warning("Lease check recovered after %.0f seconds", time.monotonic() - failing_since)
                return lease

    async def wait_active(self, lease: dict, timeout_seconds: float = 600):
        try:
            async with asyncio.timeout(timeout_seconds):
                while lease["status"] == "queued":
                    await asyncio.sleep(1)
                    lease = await self.read_lease(lease["id"], timeout_seconds)
        except TimeoutError as error:
            raise CloudError("Device provisioning timed out; inspect the lease and infrastructure events") from error
        if lease["status"] != "active":
            message = lease.get("error") or lease.get("failure_reason") or lease["status"]
            raise CloudError(f"Device is unavailable: {message}")
        return lease

    def websocket_url(self, lease_id: str, protocol: Literal["adb", "hdc"] = "adb"):
        parsed = urlsplit(self.base_url)
        scheme = "wss" if parsed.scheme == "https" else "ws"
        return urlunsplit((scheme, parsed.netloc, f"/v2/leases/{lease_id}/{protocol}", "", ""))
