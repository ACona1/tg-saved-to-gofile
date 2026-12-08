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

MB100 = 100 * 1024 * 1024


async def range_test(c, msg, off, length, label):
    total = 0
    t = time.monotonic()
    try:
        async for chunk in w._iter_chunks(c, msg.media, off, (length + w.CHUNK - 1) // w.CHUNK, threading.Event()):
            total += len(chunk)
        dt = time.monotonic() - t
        print(f"{label}: {w.human(total)} in {dt:.1f}s = {total / 1048576 / dt:.2f} MB/s", flush=True)
    except TimeoutError:
        print(f"{label}: STALL (تيليجرام وقف الاستجابة) after {time.monotonic() - t:.1f}s", flush=True)
    except Exception as e:
        print(f"{label}: ERROR {e!r} after {time.monotonic() - t:.1f}s", flush=True)


async def main():
    c = TelegramClient(StringSession(w.TG_SESSION), int(w.TG_API_ID), w.TG_API_HASH)
    await c.connect()
    print(f"authorized: {await c.is_user_authorized()}", flush=True)

    msgs = await c.get_messages("me", limit=50)
    cands = [m for m in msgs if m.file and m.file.size and m.file.size > 300 * 1024 ** 2]
    msg = max(cands, key=lambda m: m.file.size)
    print(f"file: {msg.file.name} ({w.human(msg.file.size)})", flush=True)

    cancel = threading.Event()
    tmp = tempfile.mkdtemp(prefix="selftest_")
    path = os.path.join(tmp, "out.bin")
    t = time.monotonic()
    real = await w.download_fast(c, msg, path, cancel, lambda n: None)
    dt = time.monotonic() - t
    print(f"FULL ok: {w.human(real)} in {dt:.1f}s = {real / 1048576 / dt:.2f} MB/s", flush=True)
    os.remove(path)

    # بعد تنزيل كامل: هل الطلبات اللي بعده بتشتغل؟
    await range_test(c, msg, 0, MB100, "RANGE-1 (بعد التنزيل الكامل)")
    await range_test(c, msg, MB100, MB100, "RANGE-2 (متتالي)")

    # اختبار الإلغاء
    cancel2 = threading.Event()
    path2 = os.path.join(tmp, "cancel.bin")

    async def cancel_soon():
        await asyncio.sleep(3)
        cancel2.set()
        print("cancel set", flush=True)

    async def run():
        try:
            await w.download_fast(c, msg, path2, cancel2, lambda n: None)
            return "finished"
        except w.Cancelled:
            return "cancelled"
        except Exception as e:
            return f"error {e!r}"

    t = time.monotonic()
    status = await asyncio.wait_for(run(), timeout=180)
    print(f"CANCELTEST {status} after {time.monotonic() - t:.1f}s", flush=True)
    if os.path.exists(path2):
        print(f"CANCELTEST partial: {w.human(os.path.getsize(path2))}", flush=True)
        os.remove(path2)
    os.rmdir(tmp)
    await c.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
