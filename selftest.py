# -*- coding: utf-8 -*-
"""مؤقت: اختبار التحميل المتوازي والإلغاء (يتشال بعد الاختبار)."""

import asyncio
import os
import tempfile
import threading
import time

import tg_watch as w
from telethon import TelegramClient
from telethon.sessions import StringSession


async def main():
    c = TelegramClient(StringSession(w.TG_SESSION), int(w.TG_API_ID), w.TG_API_HASH)
    await c.connect()
    print(f"authorized: {await c.is_user_authorized()}", flush=True)

    msgs = await c.get_messages("me", limit=50)
    cands = [m for m in msgs if m.file and m.file.size and m.file.size > 300 * 1024 ** 2]
    msg = max(cands, key=lambda m: m.file.size)
    print(f"file: {msg.file.name} ({w.human(msg.file.size)})", flush=True)

    cancel = threading.Event()
    done = {"n": 0}

    def on_bytes(n):
        done["n"] += n

    tmp = tempfile.mkdtemp(prefix="selftest_")
    path = os.path.join(tmp, "out.bin")
    t = time.monotonic()
    real = await w.download_fast(c, msg, path, cancel, on_bytes)
    dt = time.monotonic() - t
    print(f"SELFTEST ok: {w.human(real)} in {dt:.1f}s = {real / 1048576 / dt:.2f} MB/s", flush=True)
    print(f"SELFTEST progress-sum: {w.human(done['n'])}", flush=True)
    os.remove(path)

    # اختبار الإلغاء
    cancel2 = threading.Event()
    path2 = os.path.join(tmp, "cancel.bin")

    async def cancel_soon():
        await asyncio.sleep(3)
        cancel2.set()

    async def run():
        try:
            await w.download_fast(c, msg, path2, cancel2, lambda n: None)
            return "finished"
        except w.Cancelled:
            return "cancelled"

    t = time.monotonic()
    status = await asyncio.wait_for(run(), timeout=120)
    print(f"CANCELTEST {status} after {time.monotonic() - t:.1f}s", flush=True)
    if os.path.exists(path2):
        print(f"CANCELTEST partial size: {os.path.getsize(path2)}", flush=True)
    os.rmdir(tmp)
    await c.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
