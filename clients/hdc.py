"""Attach only the target belonging to the current ADC relay."""

import asyncio
from contextlib import suppress

from clients.api import CloudError


async def hdc(*args):
    try:
        process = await asyncio.create_subprocess_exec(
            "hdc", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as error:
        raise CloudError("Install the OpenHarmony SDK and add hdc to PATH") from error
    try:
        stdout, _ = await process.communicate()
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()
    if process.returncode:
        raise CloudError("HDC command failed")
    return stdout.decode(errors="replace").strip()


async def connect_hdc(serial):
    try:
        async with asyncio.timeout(20):
            await hdc("tconn", serial)
            while True:
                targets = await hdc("list", "targets")
                if serial in targets.split():
                    return
                await asyncio.sleep(0.25)
    except TimeoutError as error:
        raise CloudError("OpenHarmony did not register the leased HDC target") from error


async def disconnect_hdc(serial):
    with suppress(TimeoutError, CloudError, OSError):
        async with asyncio.timeout(3):
            await hdc("tconn", serial, "-remove")
