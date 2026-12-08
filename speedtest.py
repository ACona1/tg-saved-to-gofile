# -*- coding: utf-8 -*-
"""مؤقت: قياس سرعة تحميل من تيليجرام (تشغيل واحد ثم يتحذف)."""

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


class Stopped(Exception):
    pass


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


async def run_parallel(client, media, off, length, workers, cancel=None, on_bytes=None):
    piece = (length // workers) // CHUNK * CHUNK
    ranges = []
    cur = off
    for i in range(workers):
        end = off + length if i == workers - 1 else cur + piece
        ranges.append((cur, end - cur))
        cur = end

    async def work(o, ln):
        return await one_range(client, media, o, ln, cancel, on_bytes)

    tasks = [asyncio.create_task(work(o, ln)) for o, ln in ranges]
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
    client = TelegramClient(StringSession(SESSION), API_ID, API_HASH)
    await client.connect()
    print(f"authorized: {await client.is_user_authorized()}", flush=True)
    msgs = await client.get_messages("me", limit=50)
    cands = [m for m in msgs if m.file and m.file.size and m.file.size > 300 * 1024 * 1024]
    if not cands:
        print("مفيش ملف كبير للاختبار", flush=True)
        return
    msg = max(cands, key=lambda m: m.file.size)
    print(f"test file: {msg.file.name} ({human(msg.file.size)}) id={msg.id}", flush=True)

    offsets = [0, 120 * 1024 * 1024, 240 * 1024 * 1024, 360 * 1024 * 1024, 480 * 1024 * 1024, 600 * 1024 * 1024]

    await measure("1 parallel            ", lambda: run_parallel(client, msg.media, offsets[0], BLOCK, 1))
    await measure("3 parallel            ", lambda: run_parallel(client, msg.media, offsets[1], BLOCK, 3))
    await measure("6 parallel            ", lambda: run_parallel(client, msg.media, offsets[2], BLOCK, 6))
    await measure("12 parallel           ", lambda: run_parallel(client, msg.media, offsets[3], BLOCK, 12))

    # اختبار الإلغاء: 6 متوازية، وبعد ثانيتين نظبط الإلغاء
    stop = asyncio.Event()
    started = time.perf_counter()

    async def cancel_soon():
        await asyncio.sleep(2)
        stop.set()

    task = asyncio.create_task(cancel_soon())
    try:
        await run_parallel(client, msg.media, 0, 400 * 1024 * 1024, 6, cancel=stop)
        print("CANCEL TEST: لم يتوقف!", flush=True)
    except Stopped:
        print(f"CANCEL TEST: توقف بعد {time.perf_counter() - started:.1f}s", flush=True)
    finally:
        task.cancel()

    await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
