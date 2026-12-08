# -*- coding: utf-8 -*-
"""
تسجيل دخول تيليجرام على مراحل (عشان الكود ييجي على تليفونك وانت تكتبه هنا).
بيحفظ جلسة مؤقتة في %TEMP%\\opencode، وفي الآخر بيكتب StringSession في ملف
من غير ما يطبعها على الشاشة.

الاستخدام:
  python tg_login.py start  --api-id 12345 --api-hash abc... --phone +2010...
  python tg_login.py code   --code 12345
  python tg_login.py code   --code 12345 --password "كلمة سر الـ 2FA"
  python tg_login.py status
  python tg_login.py cleanup
"""

import argparse
import asyncio
import json
import os
import sys

from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError
from telethon.sessions import StringSession

BASE = os.path.join(os.environ.get("TEMP", os.environ.get("TMP", ".")), "opencode")
STATE = os.path.join(BASE, "tg_login_state.json")
SESSION_OUT = os.path.join(BASE, "tg_session.txt")


def save_state(data):
    os.makedirs(BASE, exist_ok=True)
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(data, f)


def load_state():
    if not os.path.exists(STATE):
        sys.exit("مفيش عملية تسجيل شغالة — ابدأ بـ start")
    with open(STATE, encoding="utf-8") as f:
        return json.load(f)


def build_client(state):
    return TelegramClient(
        StringSession(state["session"]),
        int(state["api_id"]),
        state["api_hash"],
        device_model="tg-to-gofile",
        system_version="Windows",
        app_version="1.0",
    )


async def cmd_start(args):
    os.makedirs(BASE, exist_ok=True)
    session = StringSession()
    client = TelegramClient(StringSession(), int(args.api_id), args.api_hash)
    await client.connect()
    sent = await client.send_code_request(args.phone)
    state = {
        "api_id": args.api_id,
        "api_hash": args.api_hash,
        "phone": args.phone,
        "phone_code_hash": sent.phone_code_hash,
        "session": client.session.save(),
    }
    save_state(state)
    await client.disconnect()
    print("تم إرسال الكود على تيليجرام. ابعته هنا بأمر code.")


async def cmd_code(args):
    state = load_state()
    client = build_client(state)
    await client.connect()
    try:
        await client.sign_in(
            phone=state["phone"],
            code=args.code,
            phone_code_hash=state["phone_code_hash"],
        )
    except SessionPasswordNeededError:
        if not args.password:
            await client.disconnect()
            print("الحساب عليه 2FA — ابعت كلمة السر: --password \"...\"")
            return
        await client.sign_in(password=args.password)

    me = await client.get_me()
    string = client.session.save()
    os.makedirs(BASE, exist_ok=True)
    with open(SESSION_OUT, "w", encoding="utf-8") as f:
        f.write(string)

    print(f"تم الدخول باسم {me.first_name} (@{me.username or me.id})")
    print(f"الـ session متسجلة في: {SESSION_OUT}")
    await client.disconnect()


async def cmd_status(_args):
    state = load_state()
    client = build_client(state)
    await client.connect()
    ok = await client.is_user_authorized()
    print("authorized" if ok else "not authorized")
    await client.disconnect()


def cmd_cleanup(_args):
    for p in (STATE,):
        if os.path.exists(p):
            os.remove(p)
    print("تم مسح الحالة المؤقتة (الـ session النهائية لسه في tg_session.txt)")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("start")
    p.add_argument("--api-id", required=True)
    p.add_argument("--api-hash", required=True)
    p.add_argument("--phone", required=True)
    p.set_defaults(func=cmd_start)

    p = sub.add_parser("code")
    p.add_argument("--code", required=True)
    p.add_argument("--password", default=None)
    p.set_defaults(func=cmd_code)

    p = sub.add_parser("status")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("cleanup")
    p.set_defaults(func=cmd_cleanup)

    args = ap.parse_args()
    if args.cmd == "cleanup":
        cmd_cleanup(args)
    else:
        asyncio.run(args.func(args))


if __name__ == "__main__":
    main()
