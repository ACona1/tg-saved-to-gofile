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
import time
from pathlib import Path

import requests
from telethon import TelegramClient, events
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

SEEN_LIMIT = 2000

BUSY = 0
STOP = None  # asyncio.Event — بيتظبط في main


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
    """غلاف على الملف عشان نحسب نسبة الرفع."""

    def __init__(self, path, on_progress):
        self._fh = open(path, "rb")
        self._size = os.path.getsize(path)
        self._done = 0
        self._cb = on_progress

    def __len__(self):
        return self._size

    def read(self, n=-1):
        data = self._fh.read(n)
        self._done += len(data)
        self._cb(self._done, self._size)
        return data

    def close(self):
        try:
            self._fh.close()
        except Exception:
            pass


def gofile_upload(path, name, on_progress):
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

    reader = ProgressReader(path, on_progress)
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
        reader = ProgressReader(path, on_progress)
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

    status = await client.send_message(msg.chat_id, f"⬇️ بنزّل: {name}", reply_to=msg.id)
    progress = {"phase": "download", "done": 0, "total": size, "note": ""}

    async def updater():
        last = ""
        while True:
            pct = int(progress["done"] * 100 / progress["total"]) if progress["total"] else 0
            phase = progress["phase"]
            if phase == "download":
                text = f"⬇️ {name}\n{pct}% — {human(progress['done'])} / {human(progress['total'])}"
            elif phase == "upload":
                text = f"⬆️ بيرفع على Gofile\n{pct}% — {human(progress['done'])} / {human(progress['total'])}"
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
        await msg.download_media(
            file=path,
            progress_callback=lambda d, t: progress.update(done=d, total=t or size),
        )
        real = os.path.getsize(path)
        progress.update(phase="upload", done=0, total=real)

        def up_cb(done, total):
            progress.update(done=done, total=total or real)

        data = await asyncio.to_thread(gofile_upload, path, name, up_cb)

        link = data.get("downloadPage") or ""
        if not link:
            raise RuntimeError("مفيش رابط في رد Gofile")

        progress.update(phase="done", note="")
        task.cancel()
        await client.edit_message(
            msg.chat_id,
            status.id,
            f"✅ تم رفع `{name}` ({human(real)})\n{link}",
        )
        print(f"[ok] {name} ({human(real)}) -> sent to Telegram", flush=True)

        if DELETE_AFTER:
            try:
                await client.delete_messages(msg.chat_id, msg.id)
            except Exception:
                pass

        if msg.id not in state["seen"]:
            state["seen"].append(msg.id)
        state.get("attempts", {}).pop(str(msg.id), None)

    except Exception as e:
        task.cancel()
        try:
            await client.edit_message(msg.chat_id, status.id, f"❌ فشل: {e}")
        except Exception:
            pass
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

    global STOP
    STOP = asyncio.Event()

    me = await client.get_me()
    watch = WATCH_CHAT
    target = me.id if watch == "me" else watch
    print(f"مراقبة الشات: {watch} (id={target}) كـ {me.first_name}", flush=True)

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
