# Telegram Saved Messages -> Gofile

أي ملف تبعته لنفسك في **Saved Messages** على تيليجرام بيتنزّل ويتحوّل تلقائيًا لرابط Gofile ويرجعلك في رسالة رد.

## الأسرار المطلوبة (Actions secrets)
- `TG_API_ID`
- `TG_API_HASH`
- `TG_SESSION` (من `make_tg_session.py`)
- `GOFILE_TOKEN`
- `GH_PAT` (PAT مع صلاحية Actions/Contents عشان يعيد تشغيل نفسه)

## اختياري (Variables)
- `GOFILE_FOLDER`
- `DELETE_AFTER_UPLOAD=1`

## ملاحظة
لينكات الرفع بتظهر في رسالة تيليجرام، مش في اللوج. استخدم الريبو ده خاص أو خليه عام بدون مشاركة لينكاتك.
