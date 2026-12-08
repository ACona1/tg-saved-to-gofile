# -*- coding: utf-8 -*-
"""
توليد StringSession لتيليجرام — بتتشغل مرة واحدة على جهازك (بيانات بسيطة جدًا).
بعدها الـ workflow بيشتغل على سيرفرات GitHub من غير ما تفتح جهازك تاني.

الخطوات:
  1) روح https://my.telegram.org/apps واعمل تطبيق → هات api_id و api_hash
  2) pip install telethon
  3) شغّل: python make_tg_session.py
  4) ادخل رقمك + الكود اللي هيوصل في تيليجرام (وكلمة سر الـ 2FA لو مفعّلة)
  5) انسخ الـ StringSession وحطه في secret اسمه TG_SESSION

تحذير: الـ session دي بتدي وصول كامل للحساب — استخدم حساب ثانوي لو ممكن،
واقدر تلغيها في أي وقت من Telegram → Devices.
"""

import os

from telethon import TelegramClient
from telethon.sessions import StringSession


def main():
    api_id = os.environ.get("TG_API_ID") or input("TG_API_ID: ").strip()
    api_hash = os.environ.get("TG_API_HASH") or input("TG_API_HASH: ").strip()

    with TelegramClient(StringSession(), int(api_id), api_hash) as client:
        me = client.get_me()
        print("\nمسجل دخول باسم:", me.first_name, f"(@{me.username})" if me.username else "")
        print("\n=== TG_SESSION (حطها في secret بنفس الاسم) ===\n")
        print(client.session.save())
        print("\n=============================================\n")


if __name__ == "__main__":
    main()
