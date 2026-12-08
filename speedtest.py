# -*- coding: utf-8 -*-
"""ظ…ط¤ظ‚طھ: ظ‚ظٹط§ط³ ط³ط±ط¹ط© طھط­ظ…ظٹظ„ ظ…ظ† طھظٹظ„ظٹط¬ط±ط§ظ… (طھط´ط؛ظٹظ„ ظˆط§ط­ط¯ ط«ظ… ظٹطھط­ط°ظپ)."""

import asyncio
import os
import time

from telethon import TelegramClient
from telethon.sessions import StringSession

API_ID = int(os.environ["TG_API_ID"])
API_HASH = os.environ["TG_API_HASH"]
SESSION = os.environ["TG_SESSION"]

CHUNK = 512 * 1024
BLOCK = 100 * 1024 * 1024


def human(n):
    return f"{n / 1048576:.1f} MB"


def mbps(n, dt):
    return n / 1048576 / dt if dt else 0


async def one_range(client, media, off, length, cancel=None, on_bytes=None):
    limit = (length + CHUNK - 1) // CHUNK
    got = 0
    async for chunk in client.iter_download(media, offset=off, limit=limit, request_size=CHUNK):
        if cancel is not None and cancel.is_set():
            raise Stopped()
        got += len(chunk)
        if on_bytes:
            on_bytes(len(chunk))
    return got


async def run_parallel(clients, media, off, length, cancel=None, on_bytes=None):
    parts = len(clients)
    piece = (length // parts) // CHUNK * CHUNK
    ranges = []
    cur = off
    for i in range(parts):
        end = off + length if i == parts - 1 else cur + piece
        ranges.append((cur, end - cur))
        cur = end

    async def work(c, o, ln):
        return await one_range(c, media, o, ln, cancel, on_bytes)

    tasks = [asyncio.create_task(work(c, o, ln)) for c, (o, ln) in zip(clients, ranges)]
    try:
        res = await asyncio.gather(*tasks)
    except BaseException:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    return sum(res)


async def measure(label, fn):
    t = time.perf_counter()
    n = await fn()
    dt = time.perf_counter() - t
    print(f"RESULT {label}: {human(n)} in {dt:.1f}s = {mbps(n, dt):.2f} MB/s", flush=True)
    return n, dt


async def main():
    main_client = TelegramClient(StringSession(SESSION), API_ID, API_HASH)
    await main_client.connect()
    msgs = await main_client.get_messages("me", limit=50)
    cands = [m for m in msgs if m.file and m.file.size and m.file.size > 300 * 1024 * 1024]
    if not cands:
        print("ظ…ظپظٹط´ ظ…ظ„ظپ ظƒط¨ظٹط± ظ„ظ„ط§ط®طھط¨ط§ط±", flush=True)
        return
    msg = max(cands, key=lambda m: m.file.size)
    print(f"test file: {msg.file.name} ({human(msg.file.size)}) id={msg.id}", flush=True)

    extra = []
    for _ in range(5):
        c = TelegramClient(StringSession(SESSION), API_ID, API_HASH)
        await c.connect()
        extra.append(c)

    offsets = [0, 120 * 1024 * 1024, 240 * 1024 * 1024, 360 * 1024 * 1024]

    await measure("1 connection          ", lambda: one_range(main_client, msg.media, 0, BLOCK))
    await measure("1 client x 3 parallel ", lambda: run_parallel([main_client] * 3, msg.media, offsets[1], BLOCK))
    await measure("1 client x 6 parallel ", lambda: run_parallel([main_client] * 6, msg.media, offsets[2], BLOCK))
    await measure("6 clients x 1         ", lambda: run_parallel(extra + [main_client], msg.media, offsets[3], BLOCK))

    # ط§ط®طھط¨ط§ط± ط§ظ„ط¥ظ„ط؛ط§ط،: 6 ط§طھطµط§ظ„ط§طھطŒ ظˆط¨ط¹ط¯ ط«ط§ظ†ظٹطھظٹظ† ظ†ط¸ط¨ط· ط§ظ„ط¥ظ„ط؛ط§ط،
    stop = asyncio.Event()
    started = time.perf_counter()

    async def cancel_soon():
        await asyncio.sleep(2)
        stop.set()

    task = asyncio.create_task(cancel_soon())
    try:
        await run_parallel(extra + [main_client], msg.media, 0, 400 * 1024 * 1024, cancel=stop)
        print("CANCEL TEST: ظ„ظ… ظٹطھظˆظ‚ظپ!", flush=True)
    except Stopped:
        print(f"CANCEL TEST: طھظˆظ‚ظپ ط¨ط¹ط¯ {time.perf_counter() - started:.1f}s", flush=True)
    finally:
        task.cancel()

    for c in extra:
        await c.disconnect()
    await main_client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())

