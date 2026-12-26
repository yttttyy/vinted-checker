"""Telegram messages: deals and AI matches (configure in the Settings tab)."""
import html
import logging

import httpx

from . import db

log = logging.getLogger("notify")


def _fmt(f: dict, it: dict) -> str:
    e = html.escape
    return (
        f"🔥 <b>{e(it.get('title') or '')}</b>\n"
        f"Фильтр: {e(f['name'])}\n"
        f"Цена: <b>{it['price']:.2f}</b> {e(it.get('currency') or '')} · рынок ≈ {it['ref_price']:.2f} "
        f"({it['ref_n']} шт., {e(it['ref_level'])})\n"
        f"Скидка: {it['discount'] * 100:.0f}% · Профит: <b>{it['profit']:+.2f}</b> · ROI {it['roi'] * 100:.0f}%\n"
        f"{e(it.get('brand') or '')} · {e(it.get('size') or '')} · {e(it.get('status') or '')}\n"
        f"Score {it['score']:.0f}\n{e(it.get('url') or '')}"
    )


def configured() -> bool:
    return bool(db.get_setting("tg_token") and db.get_setting("tg_chat_id"))


async def send_ai_match(it: dict, jpg: bytes | None) -> bool:
    e = html.escape
    head = "✅ Подходит" if it["ai_match"] == "yes" else "🤔 Возможно"
    text = (f"{head}: <b>{e((it.get('title') or '')[:250])}</b>\n"
            f"{it['price']:.2f} {e(it.get('currency') or '')} · {e(it.get('status') or '')}\n"
            f"{e(it.get('ai_reason') or '')}\n"
            f"<i>{e(it['filter_name'][:100])}</i>\n{e(it.get('url') or '')}")
    if not jpg:
        return await send_text(text)
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(f"https://api.telegram.org/bot{db.get_setting('tg_token')}/sendPhoto",
                             data={"chat_id": db.get_setting("tg_chat_id"), "caption": text, "parse_mode": "HTML"},
                             files={"photo": ("cover.jpg", jpg, "image/jpeg")})
    except httpx.HTTPError as ex:
        log.warning("telegram: %s", ex.__class__.__name__)
        return False
    if r.status_code == 400:  # e.g. an unusual photo: the text matters more
        return await send_text(text)
    if r.status_code != 200:
        log.warning("telegram: %s %s", r.status_code, r.text[:200])
    return r.status_code == 200


async def find_chat(token: str) -> tuple[str, str] | None:
    """(id, name) of the chat that wrote to the bot last, None if nobody did."""
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.get(f"https://api.telegram.org/bot{token}/getUpdates")
    if r.status_code != 200:
        raise ValueError("Telegram не принял токен")
    for u in reversed(r.json().get("result") or []):
        chat = (u.get("message") or u.get("channel_post") or u.get("my_chat_member") or {}).get("chat")
        if chat:
            return str(chat["id"]), chat.get("title") or chat.get("first_name") or ""
    return None


async def send_deal(f: dict, it: dict) -> bool:
    token = db.get_setting("tg_token")
    chat = db.get_setting("tg_chat_id")
    if not token or not chat:
        return True  # nothing configured — treat as "handled"
    min_score = float(db.get_setting("tg_min_score", "0") or 0)
    if (it.get("score") or 0) < min_score:
        return True
    return await send_text(_fmt(f, it), token, chat)


async def send_text(text: str, token: str | None = None, chat: str | None = None) -> bool:
    token = token or db.get_setting("tg_token")
    chat = chat or db.get_setting("tg_chat_id")
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.post(f"https://api.telegram.org/bot{token}/sendMessage",
                             json={"chat_id": chat, "text": text, "parse_mode": "HTML",
                                   "disable_web_page_preview": False})
        if r.status_code != 200:
            log.warning("telegram: %s %s", r.status_code, r.text[:200])
        return r.status_code == 200
    except httpx.HTTPError as e:
        log.warning("telegram: %s", e.__class__.__name__)
        return False
