# -*- coding: utf-8 -*-
"""
مراقب Saved Messages: أي ملف تبعته لنفسك على تيليجرام → بيتنزّل وبيترفع على Gofile
لوحده، وبيتبعتلك لينك التحميل ردًّا على الرسالة، مع نسبة تقدّم live.

بيشتغل على أي سيرفر (VPS / PythonAnywhere / GitHub Actions بالوضع --once).

متغيرات البيئة المطلوبة:
  TG_API_ID, TG_API_HASH, TG_SESSION     بيانات تيليجرام
  GOFILE_TOKEN                            توكن Gofile (مهم)
  GOFILE_FOLDER                           اختياري: ID فولدر Gofile
  WATCH_CHAT                              اختياري: 'me' (افتراضي) أو username/ID
  STATE_FILE                              اختياري: مسار ملف الحالة
  DELETE_AFTER_UPLOAD                     1 = يمسح الملف من Saved Messages بعد الرفع
  TG_PARALLEL                             عدد الأجزاء المتوازية للتحميل (افتراضي 6)
  TG_BOT_TOKEN                            اختياري: توكن بوت عشان يبعت زرار إلغاء

الاستخدام:
  python tg_watch.py                # شغّال علطول (daemon)
  python tg_watch.py --once         # يعالج الجديد ويقفل (للكرون)
  python tg_watch.py --backlog 10   # أول تشغيل: يعالج آخر 10 رسائل كمان
"""

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import requests
from telethon import Button, TelegramClient, events
from telethon.sessions import StringSession

BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = Path(os.environ.get("STATE_FILE") or (BASE_DIR / "tg_watch_state.json"))

TG_API_ID = os.environ.get("TG_API_ID", "").strip()
TG_API_HASH = os.environ.get("TG_API_HASH", "").strip()
TG_SESSION = os.environ.get("TG_SESSION", "").strip()
GOFILE_TOKEN = os.environ.get("GOFILE_TOKEN", "").strip()
GOFILE_FOLDER = os.environ.get("GOFILE_FOLDER", "").strip()
WATCH_CHAT = os.environ.get("WATCH_CHAT", "me").strip() or "me"
DELETE_AFTER = os.environ.get("DELETE_AFTER_UPLOAD", "0") == "1"
COMMIT_STATE = os.environ.get("COMMIT_STATE", "0") == "1"
MAX_FILE = 2 * 1024 ** 3        # حد تيليجرام للحساب العادي
MAX_FILE_PREMIUM = 4 * 1024 ** 3

# التحميل المتوازي: تيليجرام بيدّي أقصى 512KB للطلب، فبنبعت كذا طلب في نفس الوقت
CHUNK = 512 * 1024
PARALLEL = max(1, min(16, int(os.environ.get("TG_PARALLEL", "6") or 6)))
PARALLEL_MIN = 8 * 1024 ** 2
STALL_TIMEOUT = max(10, int(os.environ.get("TG_STALL_TIMEOUT", "45") or 45))

SEEN_LIMIT = 2000

CANCEL_WORDS = {
    "/cancel", "/stop", "cancel", "stop",
    "الغاء", "إلغاء", "الغى", "ألغى", "كنسل", "الغاء الملف", "إلغاء الملف",
}

CANCELS = {}   # status message id -> threading.Event
ACTIVE = {}    # original message id -> dict
BUSY = 0
STOP = None    # asyncio.Event — بيتظبط في main

BOT = None          # TelegramClient للبوت (اختياري، عشان زرار الإلغاء)
BOT_TOKEN = os.environ.get("TG_BOT_TOKEN", "").strip()
ME_ID = None        # id حساب المستخدم (للرسائل من البوت)


class Cancelled(Exception):
    pass


# ==================== الحالة ====================
def load_state():
    if STATE_FILE.exists():
        try:
            with STATE_FILE.open(encoding="utf-8") as f:
                data = json.load(f)
            return {
                "seen": data.get("seen", []),
                "attempts": data.get("attempts", {}),
                "initialized": data.get("initialized", False),
            }
        except Exception:
            pass
    return {"seen": [], "attempts": {}, "initialized": False}


def save_state(state):
    state["seen"] = state["seen"][-SEEN_LIMIT:]
    tmp = STATE_FILE.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(tmp, STATE_FILE)


def commit_state():
    """يحفظ الحالة في الريبو بعد كل ملف (مهم في وضع التشغيل الطويل)."""
    if not COMMIT_STATE:
        return
    try:
        subprocess.run(["git", "pull", "--rebase", "--autostash", "-q"],
                       cwd=BASE_DIR, check=False, capture_output=True)
        subprocess.run(["git", "add", "-f", str(STATE_FILE)],
                       cwd=BASE_DIR, check=False, capture_output=True)
        if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=BASE_DIR).returncode == 0:
            return
        subprocess.run(["git", "commit", "-q", "-m", "state: tg-watch [skip ci]"],
                       cwd=BASE_DIR, check=False, capture_output=True)
        subprocess.run(["git", "push", "-q"], cwd=BASE_DIR, check=False, capture_output=True)
        print("[state] committed", flush=True)
    except Exception as e:
        print(f"[state] commit failed: {e!r}", flush=True)


# ==================== Gofile ====================
class ProgressReader:
    """غلاف على الملف عشان نحسب نسبة الرفع + يسمح بالإلغاء وسط الرفع."""

    def __init__(self, path, on_progress, cancel=None):
        self._fh = open(path, "rb")
        self._size = os.path.getsize(path)
        self._done = 0
        self._cb = on_progress
        self._cancel = cancel

    def __len__(self):
        return self._size

    def read(self, n=-1):
        if self._cancel is not None and self._cancel.is_set():
            raise Cancelled()
        data = self._fh.read(n)
        self._done += len(data)
        self._cb(self._done, self._size)
        return data

    def close(self):
        try:
            self._fh.close()
        except Exception:
            pass


def gofile_upload(path, name, on_progress, cancel=None):
    server = "upload"
    try:
        r = requests.get("https://api.gofile.io/servers", timeout=30).json()
        servers = (r.get("data") or {}).get("servers") or []
        if servers:
            server = servers[0].get("name") or server
    except Exception:
        pass

    form = {}
    if GOFILE_TOKEN:
        form["token"] = GOFILE_TOKEN
    if GOFILE_FOLDER:
        form["folderId"] = GOFILE_FOLDER

    reader = ProgressReader(path, on_progress, cancel)
    try:
        resp = requests.post(
            f"https://{server}.gofile.io/contents/uploadfile",
            files={"file": (name, reader)},
            data=form,
            timeout=(30, 7200),
        )
    finally:
        reader.close()

    if resp.status_code == 404:
        reader = ProgressReader(path, on_progress, cancel)
        try:
            resp = requests.post(
                "https://upload.gofile.io/uploadfile",
                files={"file": (name, reader)},
                data=form,
                timeout=(30, 7200),
            )
        finally:
            reader.close()

    try:
        data = resp.json()
    except ValueError:
        raise RuntimeError(f"Gofile رجّع رد غير متوقع (HTTP {resp.status_code})")

    if data.get("status") != "ok":
        raise RuntimeError(f"Gofile رفض الرفع: {data.get('status')} {data.get('message', '')}".strip())

    return data.get("data") or {}


# ==================== أدوات ====================
def human(n):
    return f"{n / 1048576:.1f} MB" if n < 1024 ** 3 else f"{n / 1024 ** 3:.2f} GB"


def human_speed(bps):
    if bps >= 1048576:
        return f"{bps / 1048576:.1f} MB/s"
    return f"{bps / 1024:.0f} KB/s"


def fmt_eta(sec):
    try:
        sec = int(sec)
    except Exception:
        return "—"
    if sec <= 0 or sec > 86400 * 2:
        return "—"
    m, s = divmod(sec, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def safe_name(name, fallback):
    name = re.sub(r'[\\/:*?"<>|\r\n]', "_", name or "").strip(". ")
    return name or fallback


def media_info(msg):
    f = msg.file
    if not f:
        return None
    size = int(getattr(f, "size", 0) or 0)
    ext = getattr(f, "ext", "") or ""
    name = safe_name(getattr(f, "name", "") or "", f"telegram_{msg.id}{ext}")
    return name, size


def plan_parts(total, workers):
    """يقسّم الملف لأجزاء متساوية (مضاعفات 512KB) عشان التحميل المتوازي."""
    part = (total // workers) // CHUNK * CHUNK
    if part <= 0:
        return [(0, total)]
    parts = []
    off = 0
    while off < total:
        length = min(part, total - off)
        parts.append((off, length))
        off += length
    return parts


async def _iter_chunks(client, media, off, limit, cancel):
    """بيقرأ الأجزاء مع مراقبة الإلغاء كل نص ثانية، وبيفشل لو تيليجرام علّق."""
    stream = client.iter_download(media, offset=off, limit=limit, request_size=CHUNK)
    it = stream.__aiter__()
    try:
        while True:
            nxt = asyncio.ensure_future(it.__anext__())
            last = time.monotonic()
            while True:
                done, _ = await asyncio.wait({nxt}, timeout=0.5)
                if done:
                    break
                if cancel.is_set():
                    nxt.cancel()
                    await asyncio.gather(nxt, return_exceptions=True)
                    raise Cancelled()
                if time.monotonic() - last > STALL_TIMEOUT:
                    nxt.cancel()
                    await asyncio.gather(nxt, return_exceptions=True)
                    raise TimeoutError("تيليجرام بطّأ/وقف الاستجابة")
            try:
                yield nxt.result()
            except StopAsyncIteration:
                return
    finally:
        try:
            await stream.close()
        except Exception:
            pass


async def download_fast(client, msg, path, cancel, on_bytes):
    """بينزّل الملف على أجزاء متوازية عبر نفس الاتصال (أسرع بكتير من طلب واحد)."""
    total = int(getattr(msg.file, "size", 0) or 0)

    if not total or not msg.media:
        await msg.download_media(file=path)
        if cancel.is_set():
            raise Cancelled()
        return os.path.getsize(path)

    if total >= PARALLEL_MIN and PARALLEL > 1:
        parts = plan_parts(total, PARALLEL)
        with open(path, "wb") as f:
            f.truncate(total)

        async def part_worker(off, length):
            pos, remaining = off, length
            attempts = 0
            with open(path, "r+b") as fh:
                while remaining > 0:
                    try:
                        limit = (remaining + CHUNK - 1) // CHUNK
                        fh.seek(pos)
                        async for chunk in _iter_chunks(client, msg.media, pos, limit, cancel):
                            fh.write(chunk)
                            pos += len(chunk)
                            remaining -= len(chunk)
                            on_bytes(len(chunk))
                    except TimeoutError:
                        if cancel.is_set():
                            raise Cancelled()
                        attempts += 1
                        if attempts > 2:
                            raise
                        print(f"[retry] تيليجرام بطّأ — بكمّل من {human(pos)}", flush=True)
                        await asyncio.sleep(1)

        tasks = [asyncio.create_task(part_worker(o, ln)) for o, ln in parts]
        try:
            await asyncio.gather(*tasks)
        except BaseException:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise

        real = os.path.getsize(path)
        if real != total:
            raise RuntimeError(f"التحميل ناقص: {human(real)} من {human(total)}")
        return real

    with open(path, "wb") as f:
        async for chunk in _iter_chunks(client, msg.media, 0, None, cancel):
            f.write(chunk)
            on_bytes(len(chunk))
    return os.path.getsize(path)


# ==================== بوت الإلغاء (اختياري) ====================
async def control_message(name, size, status_id):
    """يبعت رسالة في شات البوت فيها زرار إلغاء. بيرجع None لو البوت مش متاح."""
    if BOT is None or ME_ID is None:
        return None
    try:
        return await BOT.send_message(
            ME_ID,
            f"⏳ جاري نقل: {name}\n{human(size)}",
            buttons=[[Button.inline("❌ إلغاء", f"cancel:{status_id}".encode())]],
        )
    except Exception as e:
        print(f"[bot] تعذر إرسال رسالة التحكم: {e!r}", flush=True)
        return None


async def control_update(ctrl, text):
    if ctrl is None:
        return
    try:
        await ctrl.edit(text)
    except Exception:
        pass


# ==================== المعالجة ====================
async def handle_message(client, msg, state):
    info = media_info(msg)
    if not info:
        return
    name, size = info

    if size > MAX_FILE:
        await client.send_message(
            msg.chat_id,
            f"⚠️ `{name}` حجمه {human(size)} — أكبر من حد التيليجرام (2 GB).",
            reply_to=msg.id,
        )
        state["seen"].append(msg.id)
        save_state(state)
        await asyncio.to_thread(commit_state)
        return

    cancel = threading.Event()
    progress = {"phase": "download", "done": 0, "total": size, "note": ""}
    started = time.monotonic()

    status = await client.send_message(msg.chat_id, f"⬇️ بنزّل: {name}", reply_to=msg.id)
    CANCELS[status.id] = cancel
    ACTIVE[msg.id] = {"name": name, "status": status.id}
    ctrl = await control_message(name, size, status.id)

    async def updater():
        last = ""
        last_t, last_d, speed = time.monotonic(), 0, 0.0
        while True:
            now = time.monotonic()
            done = progress["done"]
            total = progress["total"] or size or 1
            pct = min(100, int(done * 100 / total))
            dt = now - last_t
            if dt >= 0.7:
                inst = max(0.0, (done - last_d) / dt)
                speed = inst if speed <= 0 else speed * 0.65 + inst * 0.35
                last_t, last_d = now, done
            eta = fmt_eta((total - done) / speed) if speed > 0 else "—"
            filled = int(pct / 10)
            bar = "▰" * filled + "▱" * (10 - filled)
            if progress["phase"] == "download":
                text = (f"⬇️ بينزّل: {name}\n"
                        f"{bar} {pct}%\n"
                        f"{human(done)} / {human(total)} • {human_speed(speed)} • باقي {eta}\n\n"
                        f"⏹ للإلغاء: ابعت «الغاء»")
            elif progress["phase"] == "upload":
                text = (f"⬆️ بيرفع على Gofile: {name}\n"
                        f"{bar} {pct}%\n"
                        f"{human(done)} / {human(total)} • {human_speed(speed)} • باقي {eta}\n\n"
                        f"⏹ للإلغاء: ابعت «الغاء»")
            else:
                text = progress["note"]
            if text != last:
                try:
                    await client.edit_message(msg.chat_id, status.id, text)
                    last = text
                except Exception:
                    pass
            await asyncio.sleep(2.0)

    task = asyncio.create_task(updater())
    tmpdir = tempfile.mkdtemp(prefix="tgwatch_")
    path = os.path.join(tmpdir, name)

    try:
        def on_dl(n):
            progress["done"] += n
            progress["total"] = size

        real = await download_fast(client, msg, path, cancel, on_dl)
        progress.update(phase="upload", done=0, total=real)

        def up_cb(done, total):
            progress.update(done=done, total=total or real)

        data = None
        last_err = None
        for attempt in range(3):
            try:
                data = await asyncio.to_thread(gofile_upload, path, name, up_cb, cancel)
                break
            except Exception as e:
                last_err = e
                if cancel.is_set():
                    raise Cancelled()
                print(f"[retry] رفض Gofile ({e!r}) — بمحاولة {attempt + 1}/3", flush=True)
                await asyncio.sleep(3 * (attempt + 1))
        if data is None:
            raise last_err

        link = data.get("downloadPage") or ""
        if not link:
            raise RuntimeError("مفيش رابط في رد Gofile")

        progress.update(phase="done", note="")
        task.cancel()
        try:
            await asyncio.gather(task, return_exceptions=True)
        except Exception:
            pass
        await client.edit_message(
            msg.chat_id,
            status.id,
            f"✅ تم رفع `{name}` ({human(real)})\n{link}",
        )
        await control_update(ctrl, f"✅ خلص رفع: {name}")
        elapsed = time.monotonic() - started
        print(f"[ok] {name} ({human(real)}) in {int(elapsed)}s -> sent to Telegram", flush=True)

        if DELETE_AFTER:
            try:
                await client.delete_messages(msg.chat_id, msg.id)
            except Exception:
                pass

        if msg.id not in state["seen"]:
            state["seen"].append(msg.id)
        state.get("attempts", {}).pop(str(msg.id), None)

    except Cancelled:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        try:
            await client.edit_message(
                msg.chat_id, status.id,
                f"🚫 اتلغى: {name}\nالملف ماترفعش — ابعت الملف تاني لو عايز تحاول.",
            )
        except Exception:
            pass
        await control_update(ctrl, f"🚫 اتلغى: {name}")
        print(f"[cancel] {name}", flush=True)

    except Exception as e:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        if cancel.is_set():
            # الإلغاء ممكن يطلع في صورة خطأ من requests وسط الرفع
            try:
                await client.edit_message(
                    msg.chat_id, status.id,
                    f"🚫 اتلغى: {name}\nالملف ماترفعش — ابعت الملف تاني لو عايز تحاول.",
                )
            except Exception:
                pass
            await control_update(ctrl, f"🚫 اتلغى: {name}")
            print(f"[cancel] {name}", flush=True)
        else:
            try:
                await client.edit_message(msg.chat_id, status.id, f"❌ فشل: {e}")
            except Exception:
                pass
            await control_update(ctrl, f"❌ فشل: {name}")
            print(f"[err] {name}: {e!r}", flush=True)
            attempts = state.setdefault("attempts", {})
            attempts[str(msg.id)] = attempts.get(str(msg.id), 0) + 1
            if attempts[str(msg.id)] >= 3:
                state["seen"].append(msg.id)
                print(f"[give-up] {name}: فشل 3 مرات — هيتخطى", flush=True)
    finally:
        try:
            for f in os.listdir(tmpdir):
                os.remove(os.path.join(tmpdir, f))
            os.rmdir(tmpdir)
        except Exception:
            pass
        CANCELS.pop(status.id, None)
        ACTIVE.pop(msg.id, None)
        save_state(state)
        await asyncio.to_thread(commit_state)


async def backlog(client, me_id, state, limit):
    msgs = await client.get_messages(me_id, limit=limit)
    for m in reversed(msgs):
        if m.media and m.id not in state["seen"]:
            await handle_message(client, m, state)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="عالج الجديد واقفل")
    ap.add_argument("--backlog", type=int, default=0, help="عدد رسائل قديمة تعالجها أول مرة")
    ap.add_argument("--max-minutes", type=int, default=0, help="يقفل نفسه بعد كام دقيقة (للتشغيل الطويل)")
    args = ap.parse_args()

    for k in ("TG_API_ID", "TG_API_HASH", "TG_SESSION"):
        if not globals()[k]:
            sys.exit(f"{k} مش موجود في البيئة")

    client = TelegramClient(StringSession(TG_SESSION), int(TG_API_ID), TG_API_HASH)
    await client.connect()
    if not await client.is_user_authorized():
        sys.exit("الجلسة مش صالحة — ولّد TG_SESSION من جديد")

    global STOP, BOT, ME_ID
    STOP = asyncio.Event()

    me = await client.get_me()
    ME_ID = me.id
    watch = WATCH_CHAT
    target = me.id if watch == "me" else watch
    print(f"مراقبة الشات: {watch} (id={target}) كـ {me.first_name}", flush=True)

    if BOT_TOKEN:
        try:
            BOT = TelegramClient(StringSession(), int(TG_API_ID), TG_API_HASH)
            await BOT.start(bot_token=BOT_TOKEN)
            bot_me = await BOT.get_me()
            print(f"البوت جاهز: @{bot_me.username}", flush=True)
            try:
                # عشان البوت يقدر يبعتلك في الخاص لازم تبدأ محادثة معاه
                await client.send_message(bot_me.username, "/start")
            except Exception:
                pass

            @BOT.on(events.CallbackQuery)
            async def on_bot_cb(event):
                data = event.data or b""
                if not data.startswith(b"cancel:"):
                    return
                try:
                    key = int(data.split(b":", 1)[1])
                except Exception:
                    return
                ev = CANCELS.get(key)
                if ev is None:
                    await event.answer("الملف ده خلص أو مش شغال حاليًا", alert=True)
                    return
                ev.set()
                await event.answer("⏹ بوقف الملف…")
                await control_update(event, "🚫 اتلغى")
        except Exception as e:
            print(f"[bot] تعذر تشغيل البوت: {e!r}", flush=True)
            BOT = None

    state = load_state()
    if not state["initialized"]:
        if args.backlog:
            await backlog(client, target, state, args.backlog)
        else:
            # أول تشغيل من غير backlog: بنعتبر القديم كله متعمول عشان مانرفعش حاجة قديمة
            recent = await client.get_messages(target, limit=50)
            state["seen"] = [m.id for m in recent]
        state["initialized"] = True
        save_state(state)
        await asyncio.to_thread(commit_state)
    elif args.once or args.backlog:
        # وضع الكرون: بص على آخر الرسائل وعالج أي حاجة جديدة
        await backlog(client, target, state, max(args.backlog, 20))

    if args.once:
        save_state(state)
        await client.disconnect()
        return

    @client.on(events.NewMessage())
    async def on_new(event):
        global BUSY
        msg = event.message
        if STOP.is_set() or msg.chat_id != target or not msg.media or msg.id in state["seen"]:
            return
        BUSY += 1
        try:
            await handle_message(client, msg, state)
        finally:
            BUSY -= 1

    @client.on(events.NewMessage())
    async def on_cancel_word(event):
        msg = event.message
        if msg.chat_id != target or msg.media:
            return
        text = (msg.raw_text or "").strip().lower()
        if text not in CANCEL_WORDS:
            return
        if not CANCELS:
            await client.send_message(target, "مفيش ملف شغال دلوقتي.", reply_to=msg.id)
            return
        for ev in list(CANCELS.values()):
            ev.set()
        await client.send_message(target, "⏹ بلغت الإلغاء…", reply_to=msg.id)

    await client.send_message(target, "👀 بدأت المراقبة — أي ملف تبعته هنا هيترفع على Gofile أوتوماتيك.")
    print("watching...", flush=True)

    if args.max_minutes:
        async def stopper():
            await asyncio.sleep(args.max_minutes * 60)
            print(f"خلص وقت التشغيل ({args.max_minutes} دقيقة) — بستنى أي ملف شغال يخلص", flush=True)
            STOP.set()
            while BUSY > 0:
                await asyncio.sleep(3)
            try:
                await client.send_message(target, "🔄 بقفل الرن ده وبرجع أشغّل واحد جديد تلقائيًا.")
            except Exception:
                pass
            await client.disconnect()

        asyncio.create_task(stopper())

    await client.run_until_disconnected()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
