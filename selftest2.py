# -*- coding: utf-8 -*-
"""مؤقت: اختبار إلغاء وسرعة تحميل صغير (يتشال بعد الاختبار)."""

import asyncio
import threading
import time

import tg_watch as w
from telethon import TelegramClient
from telethon.sessions import StringSession

LIMIT = 100  # 100 chunks x 512KB = ~51.2 MB


async def cancel_test(c, msg):
    cancel = threading.Event()

    async def setter():
        await asyncio.sleep(2)
        cancel.set()
        print("cancel set", flush=True)

    st = asyncio.create_task(setter())
    total = 0
    t = time.monotonic()
    try:
        async for chunk in w._iter_chunks(c, msg.media, 0, LIMIT, cancel):
            total += len(chunk)
        res = "finished"
    except w.Cancelled:
        res = "cancelled"
    dt = time.monotonic() - t
    await st
    print(f"CANCELTEST: {res} after {dt:.1f}s, got {total / 1048576:.1f} MB", flush=True)


async def main():
    c = TelegramClient(StringSession(w.TG_SESSION), int(w.TG_API_ID), w.TG_API_HASH)
    await c.connect()
    print(f"authorized: {await c.is_user_authorized()}", flush=True)
    msgs = await c.get_messages("me", limit=50)
    cands = [m for m in msgs if m.file and m.file.size and m.file.size > 300 * 1024 ** 2]
    msg = max(cands, key=lambda m: m.file.size)
    await cancel_test(c, msg)
    await c.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
