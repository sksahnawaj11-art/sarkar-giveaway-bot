import asyncio
import html
import json
import logging
import random
import re
import time
import urllib.error
import urllib.request
from typing import Any

from config import BOT_TOKEN, MONGO_DB_NAME, MONGO_URI, OWNER_ID
from db import Database
from tg import TelegramAPI
from ui import (
    TAGLINES,
    compute_winners,
    fmt_date,
    fmt_ist,
    make_btn,
    render_bc_progress_text,
    render_fj_prompt,
    render_help_text,
    render_live_text,
    render_oc_home_keyboard,
    render_oc_home_text,
    render_oc_log_keyboard,
    render_oc_log_text,
    render_oc_stats_text,
    render_owner_keyboard,
    render_owner_text,
    render_poll_keyboard,
    render_poll_text,
    render_winner_post_text,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
log = logging.getLogger("sarkar.bot")

RANDOM_EMOJIS = ["🔥", "❤️", "⭐", "🎯", "⚡", "👑", "💎", "✨", "🚀", "🏆", "🎉", "🌟"]

db = Database(MONGO_URI, MONGO_DB_NAME)
tg = TelegramAPI(BOT_TOKEN)
BOT_ID = 0
BOT_USERNAME = ""
BOT_NAME = ""
_bot_meta_ts = 0.0
_refresh_tasks: dict[str, asyncio.Task] = {}
_last_prune: dict[int, float] = {}
_panel_views: dict[int, tuple[str, int, int]] = {}
_broadcast_running = False
_broadcast_cancel = False
_last_bc_failed: list[dict[str, Any]] = []


def is_owner(user_id: int) -> bool:
    return int(user_id) == int(OWNER_ID)


def _api_post_sync(method: str, payload: dict[str, Any], timeout: int = 20) -> dict[str, Any]:
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            return json.loads(raw)
        except Exception:
            return {"ok": False, "error_code": e.code, "description": raw[:200]}
    except Exception as e:
        return {"ok": False, "error_code": 0, "description": str(e)[:200]}


async def _send_html(chat_id: int, text: str, reply_markup: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "chat_id": int(chat_id),
        "text": text,
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup
    return await asyncio.to_thread(_api_post_sync, "sendMessage", payload)


async def _edit_html(
    chat_id: int,
    message_id: int,
    text: str,
    reply_markup: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "chat_id": int(chat_id),
        "message_id": int(message_id),
        "text": text,
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup
    return await asyncio.to_thread(_api_post_sync, "editMessageText", payload)


async def _copy_message(chat_id: int, from_chat_id: int, message_id: int) -> dict[str, Any]:
    payload = {
        "chat_id": int(chat_id),
        "from_chat_id": int(from_chat_id),
        "message_id": int(message_id),
    }
    return await asyncio.to_thread(_api_post_sync, "copyMessage", payload)


async def _get_updates(offset: int, timeout: int = 30) -> list[dict[str, Any]]:
    payload = {
        "offset": int(offset),
        "timeout": int(timeout),
        "allowed_updates": [
            "message",
            "callback_query",
            "chat_member",
            "my_chat_member",
            "chat_join_request",
        ],
    }
    res = await asyncio.to_thread(_api_post_sync, "getUpdates", payload, timeout + 15)
    if not res.get("ok"):
        log.warning("getUpdates error (%s): %s", res.get("error_code"), res.get("description"))
        await asyncio.sleep(2.0)
        return []
    return list(res.get("result") or [])


async def _live_is_member(chat_id: int, user_id: int) -> bool | None:
    res = await asyncio.to_thread(
        _api_post_sync,
        "getChatMember",
        {"chat_id": int(chat_id), "user_id": int(user_id)},
        15,
    )
    if not res.get("ok"):
        desc = str(res.get("description", "")).lower()
        if "user not found" in desc or "participant_id_invalid" in desc:
            return False
        return None
    member = res.get("result") or {}
    status = member.get("status", "")
    if status in ("member", "administrator", "creator"):
        return True
    if status == "restricted":
        return bool(member.get("is_member", False))
    return False


async def _delete_msg(chat_id: int, message_id: int) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(
            _api_post_sync,
            "deleteMessage",
            {"chat_id": int(chat_id), "message_id": int(message_id)},
        )
    except Exception as e:
        return {"ok": False, "error_code": 0, "description": str(e)[:120]}


def _is_gone_err(res: dict[str, Any]) -> bool:
    low = str(res.get("description", "")).lower()
    return any(
        k in low
        for k in (
            "message to edit not found",
            "message_id_invalid",
            "chat not found",
            "bot was kicked",
            "bot is not a member",
            "deactivated",
        )
    )


async def _probe_post_alive(
    chat_id: int,
    message_id: int,
    poll: dict[str, Any],
    ucfg: dict[str, Any],
) -> bool:
    if not poll.get("candidates"):
        return True
    kb = render_poll_keyboard(
        poll,
        vote_emoji_id=str(ucfg.get("vote_emoji_id") or ""),
        vote_emoji_text=str(ucfg.get("vote_emoji_text") or ""),
    )
    res = await asyncio.to_thread(
        _api_post_sync,
        "editMessageReplyMarkup",
        {"chat_id": int(chat_id), "message_id": int(message_id), "reply_markup": kb},
    )
    if res.get("ok"):
        return True
    if _is_gone_err(res):
        return False
    return True


async def prune_dead_live_polls(owner_id: int | None = None, force: bool = False) -> int:
    key = int(owner_id) if owner_id is not None else -1
    now = time.monotonic()
    if not force and (now - _last_prune.get(key, 0.0)) < 3.0:
        return 0
    _last_prune[key] = now

    if owner_id is not None:
        polls = await get_live_polls(int(owner_id))
    else:
        polls = await db.polls.find({"status": "live"}).to_list(length=500)

    removed = 0
    ucfg_cache: dict[int, dict[str, Any]] = {}
    for poll in polls:
        pid = poll["_id"]
        p_owner = int(poll.get("owner_id", OWNER_ID))
        pub_list = list(poll.get("published") or [])
        if not pub_list:
            await db.delete_poll(pid, owner_id=p_owner)
            removed += 1
            continue
        if p_owner not in ucfg_cache:
            ucfg_cache[p_owner] = await db.get_user_cfg(p_owner)
        ucfg = ucfg_cache[p_owner]
        alive_pubs: list[dict[str, Any]] = []
        for pub in pub_list:
            if await _probe_post_alive(int(pub["chat_id"]), int(pub["message_id"]), poll, ucfg):
                alive_pubs.append(pub)
        if not alive_pubs:
            await db.delete_poll(pid, owner_id=p_owner)
            removed += 1
            asyncio.create_task(send_log(
                "🗑 <b>ʟɪᴠᴇ ᴘᴏꜱᴛ ᴀᴜᴛᴏ-ᴄʟᴇᴀʀᴇᴅ</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                f"<blockquote>• ᴛɪᴛʟᴇ : <b>{html.escape(poll.get('title', pid))}</b>\n"
                f"• ʀᴇᴀꜱᴏɴ : Channel/Group se post delete ho gaya\n"
                f"• ᴛɪᴍᴇ : {fmt_ist(int(time.time()))}</blockquote>"
            ))
        elif len(alive_pubs) != len(pub_list):
            await db.update_published(pid, alive_pubs)
    return removed


def _friendly_err(res: dict[str, Any]) -> tuple[str, bool]:
    raw = str(res.get("description", "Unknown error"))
    low = raw.lower()
    if "upgraded to a supergroup" in low:
        return "Group upgraded to supergroup", True
    if "bot was kicked" in low or "chat not found" in low or "not a member" in low or "deactivated" in low:
        return ("Bot kicked/removed" if "kicked" in low else "Chat not found/left"), True
    if "not enough rights" in low or "need administrator" in low or "chat_write_forbidden" in low or "no rights" in low:
        return "Post permission nahi hai", False
    if "forbidden" in low or "blocked" in low:
        return "Permission denied/blocked", True
    if res.get("error_code") == 429:
        return "Rate limit (429)", False
    return raw[:45], False


def _user_tag(user: dict[str, Any] | None, fallback_id: int = 0) -> str:
    if not user:
        return f"<code>{fallback_id}</code>"
    uid = int(user.get("id", fallback_id))
    name = html.escape((user.get("first_name") or "User")[:50])
    uname = f" (@{html.escape(user['username'])})" if user.get("username") else ""
    return f'<a href="tg://user?id={uid}">{name}</a>{uname} [<code>{uid}</code>]'


async def get_live_polls(owner_id: int) -> list[dict[str, Any]]:
    polls = await db.list_polls(owner_id)
    return [p for p in polls if p.get("status") == "live"]


async def send_log(text: str, reply_markup: dict[str, Any] | None = None) -> None:
    try:
        gcfg = await db.get_global()
        log_cid = gcfg.get("log_chat_id")
        if not gcfg.get("log_enabled") or not log_cid:
            return
        res = await _send_html(int(log_cid), text, reply_markup)
        if not res.get("ok"):
            log.warning("Log send failed (%s): %s", log_cid, res.get("description"))
    except Exception:
        log.exception("send_log error")


async def notify_owner_dm(text: str, reply_markup: dict[str, Any] | None = None) -> None:
    try:
        if not OWNER_ID:
            return
        await _send_html(int(OWNER_ID), text, reply_markup)
    except Exception:
        log.exception("notify_owner_dm error")


async def notify_user_start(from_user: dict[str, Any], is_new: bool, is_revisit: bool) -> None:
    uid = int(from_user.get("id", 0))
    if not uid or is_owner(uid):
        return
    if not is_new and not is_revisit:
        return
    stats = await db.get_global_stats()
    now_str = fmt_ist(int(time.time()))
    badge = "🆕 <b>ɴᴇᴡ ᴜꜱᴇʀ ꜱᴛᴀʀᴛᴇᴅ</b>" if is_new else "🔄 <b>ᴜꜱᴇʀ ʀᴇ-ꜱᴛᴀʀᴛᴇᴅ ʙᴏᴛ</b>"
    text = (
        f"{badge}\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "<blockquote>"
        f"• ᴜꜱᴇʀ : {_user_tag(from_user, uid)}\n"
        f"• ᴛᴏᴛᴀʟ ᴜꜱᴇʀꜱ : <b>{stats['total_users']}</b>\n"
        f"• ᴛɪᴍᴇ : {now_str}"
        "</blockquote>"
    )
    await send_log(text)


async def check_bot_fj_status(user_id: int) -> str:
    if is_owner(user_id):
        return "owner"
    gcfg = await db.get_global()
    fj_cid = gcfg.get("bot_fj_chat_id")
    if not bool(gcfg.get("bot_fj_enabled", False)) or not fj_cid:
        return "off"
    cid = int(fj_cid)
    member_ok = await _live_is_member(cid, user_id)
    if member_ok is True:
        await db.delete_join_request(cid, user_id)
        return "member"
    if await db.has_join_request(cid, user_id):
        return "request"
    if member_ok is False:
        return "not_joined"
    return "error"


async def ensure_bot_join(
    chat_id: int,
    user_id: int,
    cq_id: str | None = None,
    edit_msg_id: int | None = None,
    status_hint: str | None = None,
) -> bool:
    status = status_hint or await check_bot_fj_status(user_id)
    if status in ("owner", "off", "member", "request"):
        return True
    gcfg = await db.get_global()
    fj_title = gcfg.get("bot_fj_title") or "Official Channel"
    fj_user = gcfg.get("bot_fj_username") or ""
    fj_link = gcfg.get("bot_fj_link") or (f"https://t.me/{fj_user}" if fj_user else "")
    extra = "ᴍᴇᴍʙᴇʀꜱʜɪᴘ ᴠᴇʀɪꜰʏ ɴᴀʜɪ ʜᴏ ᴘᴀʏɪ. ᴛʜᴏᴅɪ ᴅᴇʀ ʙᴀᴀᴅ ᴠᴇʀɪꜰʏ ᴅᴀʙᴀᴏ." if status == "error" else ""
    alert_txt = "Could not verify join. Try again." if status == "error" else "Pehle join ya request bhejo, phir Verify dabao!"

    text, kb = render_fj_prompt(fj_title, fj_link, extra)
    if cq_id:
        await tg.answer_callback(cq_id, alert_txt, show_alert=True)
    if edit_msg_id:
        res = await _edit_html(chat_id, edit_msg_id, text, kb)
        if res.get("ok"):
            return False
    await _send_html(chat_id, text, kb)
    return False


async def _sync_bot_identity(force: bool = False) -> None:
    global BOT_ID, BOT_USERNAME, BOT_NAME, _bot_meta_ts
    if not force and BOT_NAME and (time.monotonic() - _bot_meta_ts) < 60:
        return
    try:
        me = await tg.get_me()
        if me:
            BOT_ID = int(me["id"])
            BOT_USERNAME = (me.get("username") or "").strip().lstrip("@")
            BOT_NAME = (me.get("first_name") or "").strip()
            _bot_meta_ts = time.monotonic()
    except Exception:
        log.exception("get_me refresh error")


async def send_panel(chat_id: int, user_id: int, edit_msg_id: int | None = None) -> None:
    await prune_dead_live_polls(user_id)
    poll = await db.get_active_poll(user_id)
    live_polls = await get_live_polls(user_id)
    await _sync_bot_identity()
    text = render_owner_text(poll, live_polls, bot_name=BOT_NAME, bot_username=BOT_USERNAME)
    kb = render_owner_keyboard(is_owner_user=is_owner(user_id))
    if edit_msg_id:
        res = await _edit_html(chat_id, edit_msg_id, text, kb)
        if res.get("ok"):
            _panel_views[user_id] = ("home", chat_id, edit_msg_id)
            return
    sent = await _send_html(chat_id, text, kb)
    mid = (sent.get("result") or {}).get("message_id")
    if mid:
        _panel_views[user_id] = ("home", chat_id, int(mid))


async def show_live(chat_id: int, user_id: int, edit_msg_id: int | None = None) -> None:
    await prune_dead_live_polls(user_id, force=True)
    live_polls = await get_live_polls(user_id)
    text = render_live_text(live_polls)
    kb = {
        "inline_keyboard": [
            [make_btn("🔄 ʀᴇꜰʀᴇꜱʜ", "m:live", style="primary"), make_btn("⏹ ꜱᴛᴏᴘ ᴠᴏᴛᴇ", "m:stop", style="danger")],
            [make_btn("⬅️ ʙᴀᴄᴋ", "m:home", style="primary")],
        ]
    }
    if edit_msg_id:
        res = await _edit_html(chat_id, edit_msg_id, text, kb)
        if res.get("ok"):
            _panel_views[user_id] = ("live", chat_id, edit_msg_id)
            return
    sent = await _send_html(chat_id, text, kb)
    mid = (sent.get("result") or {}).get("message_id")
    if mid:
        _panel_views[user_id] = ("live", chat_id, int(mid))


async def show_emoji(chat_id: int, user_id: int, edit_msg_id: int | None = None) -> None:
    _panel_views.pop(user_id, None)
    ucfg = await db.get_user_cfg(user_id)
    etext = ucfg.get("vote_emoji_text") or ""
    eid = ucfg.get("vote_emoji_id") or ""
    cur = etext if etext else (f"Custom ID: {eid}" if eid else "ɴᴏɴᴇ")
    text = (
        f"😀 <b>ʙᴜᴛᴛᴏɴ ᴇᴍᴏᴊɪ</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        f"<blockquote>• ᴄᴜʀʀᴇɴᴛ : <b>{html.escape(cur)}</b>\n"
        "ᴋᴏɪ ʙʜɪ ɴᴏʀᴍᴀʟ ᴇᴍᴏᴊɪ ʙʜᴇᴊᴏ (🔥, ❤️, 👍) ʏᴀ <b>ʀᴀɴᴅᴏᴍ</b> ᴅᴀʙᴀᴏ.</blockquote>"
    )
    kb = {
        "inline_keyboard": [
            [make_btn("🎲 ʀᴀɴᴅᴏᴍ", "em:rand", style="success"), make_btn("❌ ʜᴀᴛᴀᴏ", "em:clear", style="danger")],
            [make_btn("⬅️ ʙᴀᴄᴋ", "m:home", style="primary")],
        ]
    }
    if edit_msg_id:
        res = await _edit_html(chat_id, edit_msg_id, text, kb)
        if res.get("ok"):
            return
    await _send_html(chat_id, text, kb)


async def show_candidates(chat_id: int, user_id: int, poll: dict[str, Any], edit_msg_id: int | None = None) -> None:
    _panel_views.pop(user_id, None)
    cands = sorted(poll.get("candidates", []), key=lambda x: x["slot"])
    rows = [
        [make_btn(f"{c['name']} • {c.get('votes', 0)}", "m:addc"), make_btn("🗑", f"rm:{c['slot']}", style="danger")]
        for c in cands
    ]
    if not cands:
        rows.append([make_btn('⚡ ᴜꜱᴇ ᴅᴇꜰᴀᴜʟᴛ "ᴠᴏᴛᴇ"', "btn:default", style="success")])
    rows.append([make_btn("⬅️ ʙᴀᴄᴋ", "m:home", style="primary")])
    status_note = (
        "<i>Abhi koi button set nahi hai — seedha post karoge to automatic <b>Vote</b> button aayega.</i>\n"
        if not cands
        else ""
    )
    text = (
        f"🗳 <b>ᴠᴏᴛᴇ ʙᴜᴛᴛᴏɴ ɴᴀᴍᴇ — {html.escape(poll['title'])}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        f"{status_note}"
        "<blockquote>• Button naam bhejo (1 line = 1 button):\n"
        "<code>Vote</code> ya <code>Rocky\nRahul</code>\n"
        "• Rename: <code>1: New Name</code>\n"
        "• Khaali chhodna ho to <code>skip</code> likho ya Back dabao.</blockquote>"
    )
    if edit_msg_id:
        res = await _edit_html(chat_id, edit_msg_id, text, {"inline_keyboard": rows})
        if res.get("ok"):
            return
    await _send_html(chat_id, text, {"inline_keyboard": rows})


async def show_oc_home(chat_id: int, user_id: int, edit_msg_id: int | None = None) -> None:
    _panel_views.pop(user_id, None)
    gcfg = await db.get_global()
    stats = await db.get_global_stats()
    fj_active = bool(gcfg.get("bot_fj_enabled", False) and gcfg.get("bot_fj_chat_id"))
    log_active = bool(gcfg.get("log_enabled", False) and gcfg.get("log_chat_id"))
    fj_cid = gcfg.get("bot_fj_chat_id")
    pending_reqs = await db.count_join_requests(int(fj_cid)) if fj_cid else 0
    text = render_oc_home_text(gcfg, stats, pending_reqs)
    kb = render_oc_home_keyboard(
        fj_active,
        log_active,
        int(stats.get("total_channels", 0)),
        int(stats.get("total_groups", 0)),
    )
    if edit_msg_id:
        res = await _edit_html(chat_id, edit_msg_id, text, kb)
        if res.get("ok"):
            return
    await _send_html(chat_id, text, kb)


async def show_oc_log(chat_id: int, edit_msg_id: int | None = None) -> None:
    gcfg = await db.get_global()
    log_active = bool(gcfg.get("log_enabled", False) and gcfg.get("log_chat_id"))
    text = render_oc_log_text(gcfg)
    kb = render_oc_log_keyboard(log_active)
    if edit_msg_id:
        res = await _edit_html(chat_id, edit_msg_id, text, kb)
        if res.get("ok"):
            return
    await _send_html(chat_id, text, kb)


async def show_oc_stats(chat_id: int, edit_msg_id: int | None = None) -> None:
    stats = await db.get_global_stats()
    text = render_oc_stats_text(stats)
    kb = {
        "inline_keyboard": [
            [make_btn(f"👥 ᴜꜱᴇʀꜱ ʟɪꜱᴛ ({stats['total_users']})", "oc:users:0", style="primary")],
            [
                make_btn(f"📢 ᴄʜᴀɴɴᴇʟꜱ ({stats['total_channels']})", "oc:chans:0", style="success"),
                make_btn(f"🏘 ɢʀᴏᴜᴘꜱ ({stats['total_groups']})", "oc:groups:0", style="primary"),
            ],
            [make_btn("🔄 ʀᴇꜰʀᴇꜱʜ", "oc:stats", style="success")],
            [make_btn("⬅️ ᴏᴡɴᴇʀ ᴄᴏɴᴛʀᴏʟ", "oc:home", style="primary")],
        ]
    }
    if edit_msg_id:
        res = await _edit_html(chat_id, edit_msg_id, text, kb)
        if res.get("ok"):
            return
    await _send_html(chat_id, text, kb)


async def show_oc_users(chat_id: int, page: int, edit_msg_id: int) -> None:
    items = await db.get_user_summaries()
    per_page = 8
    max_page = max(0, (len(items) - 1) // per_page) if items else 0
    page = max(0, min(page, max_page))
    chunk = items[page * per_page : (page + 1) * per_page]

    lines = [
        f"👥 <b>ᴀʟʟ ᴜꜱᴇʀꜱ ({len(items)})</b> — ᴘᴀɢᴇ {page + 1}/{max_page + 1}",
        "━━━━━━━━━━━━━━━━━━━━━━",
    ]
    rows: list[list[dict[str, Any]]] = []
    if not chunk:
        lines.append("ᴀʙʜɪ ᴋᴏɪ ᴜꜱᴇʀ ɴᴀʜɪ ʜᴀɪ.")
    for u in chunk:
        label = f"{u['first_name'][:14]} • Ch:{u['channels']} Gr:{u['groups']} P:{u['polls']}"
        rows.append([make_btn(label[:58], f"oc:u:{u['user_id']}:0", style="primary")])

    nav: list[dict[str, Any]] = []
    if page > 0:
        nav.append(make_btn("⬅️ ᴘʀᴇᴠ", f"oc:users:{page - 1}"))
    if page < max_page:
        nav.append(make_btn("ɴᴇxᴛ ➡️", f"oc:users:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([make_btn("⬅️ ꜱᴛᴀᴛꜱ", "oc:stats", style="primary")])
    await _edit_html(chat_id, edit_msg_id, "\n".join(lines), {"inline_keyboard": rows})


async def show_oc_user_detail(chat_id: int, target_uid: int, page: int, edit_msg_id: int) -> None:
    u = await db.get_user(target_uid)
    chats = await db.get_user_all_chats(target_uid)
    polls = await db.list_polls(target_uid)
    ch_n = sum(1 for c in chats if c.get("chat_type") == "channel")
    gr_n = sum(1 for c in chats if c.get("chat_type") in ("group", "supergroup"))

    name = html.escape((u or {}).get("first_name") or f"User {target_uid}")
    uname = f"@{(u or {}).get('username')}" if (u or {}).get("username") else "None"
    joined = fmt_date((u or {}).get("joined_at", 0))
    blocked = "Yes" if (u or {}).get("blocked") else "No"

    lines = [
        f"👤 <b>{name}</b>",
        "━━━━━━━━━━━━━━━━━━━━━━",
        "<blockquote>"
        f"• ɪᴅ : <code>{target_uid}</code>\n"
        f"• ᴜꜱᴇʀɴᴀᴍᴇ : {html.escape(uname)}\n"
        f"• ᴊᴏɪɴᴇᴅ : {joined}  •  ʙʟᴏᴄᴋᴇᴅ : {blocked}\n"
        f"• 📢 {ch_n}  •  🏘 {gr_n}  •  🗳 {len(polls)}"
        "</blockquote>",
    ]
    if chats:
        lines.append("\n<b>📢 / 🏘 ᴄʜᴀᴛꜱ :</b>")
        for ch in chats[:10]:
            k_icon = "🏘" if ch.get("chat_type") in ("group", "supergroup") else "📢"
            c_uname = f"@{ch['username']}" if ch.get("username") else str(ch["chat_id"])
            lines.append(f"  {k_icon} {html.escape(ch['title'][:26])} — <code>{html.escape(c_uname)}</code>")
        if len(chats) > 10:
            lines.append(f"  <i>+{len(chats) - 10} ᴀᴜʀ ᴄʜᴀᴛꜱ</i>")

    per_page = 6
    max_page = max(0, (len(polls) - 1) // per_page) if polls else 0
    page = max(0, min(page, max_page))
    p_chunk = polls[page * per_page : (page + 1) * per_page]

    rows: list[list[dict[str, Any]]] = []
    if p_chunk:
        lines.append(f"\n<b>🗳 ɢɪᴠᴇᴀᴡᴀʏꜱ ({page + 1}/{max_page + 1}):</b>")
    for p in p_chunk:
        st = p.get("status", "draft")
        icon = "🟢" if st == "live" else ("⏹" if st == "ended" else "📝")
        tot = sum(int(c.get("votes", 0)) for c in p.get("candidates", []))
        rows.append([make_btn(f"{icon} {p['title'][:28]} ({tot} votes)", f"oc:p:{p['_id']}", style="primary")])

    nav: list[dict[str, Any]] = []
    if page > 0:
        nav.append(make_btn("⬅️ ᴘʀᴇᴠ", f"oc:u:{target_uid}:{page - 1}"))
    if page < max_page:
        nav.append(make_btn("ɴᴇxᴛ ➡️", f"oc:u:{target_uid}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([make_btn("⬅️ ᴜꜱᴇʀꜱ ʟɪꜱᴛ", "oc:users:0", style="primary")])
    await _edit_html(chat_id, edit_msg_id, "\n".join(lines)[:3950], {"inline_keyboard": rows})


async def show_oc_chats(chat_id: int, chat_kind: str, page: int, edit_msg_id: int) -> None:
    recs = await db.get_all_channel_records(chat_kind=chat_kind)
    per_page = 10
    max_page = max(0, (len(recs) - 1) // per_page) if recs else 0
    page = max(0, min(page, max_page))
    chunk = recs[page * per_page : (page + 1) * per_page]

    is_grp = chat_kind == "group"
    head = f"🏘 <b>ᴀʟʟ ɢʀᴏᴜᴘꜱ ({len(recs)})</b>" if is_grp else f"📢 <b>ᴀʟʟ ᴄʜᴀɴɴᴇʟꜱ ({len(recs)})</b>"
    cb_pfx = "oc:groups" if is_grp else "oc:chans"
    st_map = {"creator": "👑 Owner", "administrator": "✅ Admin", "saved": "📌 Saved"}
    lines = [f"{head} — ᴘᴀɢᴇ {page + 1}/{max_page + 1}", "━━━━━━━━━━━━━━━━━━━━━━"]
    if not chunk:
        lines.append("ᴀʙʜɪ ᴋᴏɪ ᴀᴄᴛɪᴠᴇ ɢʀᴏᴜᴘ ɴᴀʜɪ ᴍɪʟᴀ." if is_grp else "ᴀʙʜɪ ᴋᴏɪ ᴀᴄᴛɪᴠᴇ ᴄʜᴀɴɴᴇʟ ɴᴀʜɪ ᴍɪʟᴀ.")
    for r in chunk:
        if r.get("username"):
            ref = f"@{html.escape(r['username'])} • <code>{r['chat_id']}</code>"
        else:
            ref = f"<code>{r['chat_id']}</code>"
        st_lbl = st_map.get(r.get("status", ""), html.escape(r.get("status", "unknown")))
        if r.get("added_by"):
            aname = html.escape(r.get("added_by_name") or str(r["added_by"]))
            aun = f" (@{html.escape(r['added_by_username'])})" if r.get("added_by_username") else ""
            by_txt = f"{aname}{aun} [<code>{r['added_by']}</code>]"
        elif r["owners"]:
            by_txt = ", ".join(f"<code>{x}</code>" for x in r["owners"][:2])
        else:
            by_txt = "unknown"
        lines.append(
            f"• <b>{html.escape(r['title'][:28])}</b>\n"
            f"  ├ ɪᴅ: {ref}\n"
            f"  └ ꜱᴛᴀᴛᴜꜱ: {st_lbl} • ʙʏ: {by_txt}"
        )

    rows: list[list[dict[str, Any]]] = []
    nav: list[dict[str, Any]] = []
    if page > 0:
        nav.append(make_btn("⬅️ ᴘʀᴇᴠ", f"{cb_pfx}:{page - 1}"))
    if page < max_page:
        nav.append(make_btn("ɴᴇxᴛ ➡️", f"{cb_pfx}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([make_btn("🔄 ʀᴇꜰʀᴇꜱʜ", f"{cb_pfx}:{page}", style="success")])
    rows.append([
        make_btn("⬅️ ꜱᴛᴀᴛꜱ", "oc:stats", style="primary"),
        make_btn("👑 ᴏᴡɴᴇʀ ᴄᴏɴᴛʀᴏʟ", "oc:home", style="primary"),
    ])
    await _edit_html(chat_id, edit_msg_id, "\n".join(lines)[:3950], {"inline_keyboard": rows})


async def show_bc_failed(chat_id: int, page: int, edit_msg_id: int) -> None:
    if not _last_bc_failed:
        await _edit_html(
            chat_id,
            edit_msg_id,
            "✅ <b>ᴋᴏɪ ꜰᴀɪʟᴇᴅ ᴄʜᴀɴɴᴇʟ / ɢʀᴏᴜᴘ ɴᴀʜɪ ʜᴀɪ!</b>",
            {"inline_keyboard": [[make_btn("⬅️ ᴏᴡɴᴇʀ ᴄᴏɴᴛʀᴏʟ", "oc:home", style="primary")]]},
        )
        return
    per_page = 12
    max_page = max(0, (len(_last_bc_failed) - 1) // per_page)
    page = max(0, min(page, max_page))
    chunk = _last_bc_failed[page * per_page : (page + 1) * per_page]
    lines = [
        f"❌ <b>ꜰᴀɪʟᴇᴅ ᴄʜᴀᴛꜱ ({len(_last_bc_failed)})</b> — ᴘᴀɢᴇ {page + 1}/{max_page + 1}",
        "━━━━━━━━━━━━━━━━━━━━━━",
    ]
    for fc in chunk:
        k_icon = "🏘" if fc.get("kind") == "group" else "📢"
        s_icon = "💀" if fc.get("dead") else "❌"
        lines.append(
            f"{s_icon}{k_icon} <b>{html.escape(fc['title'][:26])}</b> (<code>{html.escape(fc['ref'])}</code>)\n"
            f"   └ <i>{html.escape(fc['reason'])}</i>"
        )
    rows: list[list[dict[str, Any]]] = []
    nav: list[dict[str, Any]] = []
    if page > 0:
        nav.append(make_btn("⬅️ ᴘʀᴇᴠ", f"oc:bcfailed:{page - 1}"))
    if page < max_page:
        nav.append(make_btn("ɴᴇxᴛ ➡️", f"oc:bcfailed:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([make_btn("⬅️ ᴏᴡɴᴇʀ ᴄᴏɴᴛʀᴏʟ", "oc:home", style="primary")])
    await _edit_html(chat_id, edit_msg_id, "\n".join(lines)[:3950], {"inline_keyboard": rows})


async def refresh_poll_posts(poll_id: str, poll_override: dict[str, Any] | None = None) -> int:
    poll = poll_override or await db.get_poll(poll_id)
    if not poll:
        return 0
    owner_uid = int(poll.get("owner_id", OWNER_ID))
    ucfg = await db.get_user_cfg(owner_uid)
    text = render_poll_text(poll)
    kb = render_poll_keyboard(
        poll,
        vote_emoji_id=str(ucfg.get("vote_emoji_id") or ""),
        vote_emoji_text=str(ucfg.get("vote_emoji_text") or ""),
    )
    pub_list = list(poll.get("published") or [])
    alive_pubs: list[dict[str, Any]] = []
    updated = 0
    for pub in pub_list:
        cid = int(pub["chat_id"])
        mid = int(pub["message_id"])
        if pub.get("has_photo"):
            res = await tg.edit_message_caption(cid, mid, text, kb)
        else:
            res = await _edit_html(cid, mid, text, kb)
        if res.get("ok"):
            updated += 1
            alive_pubs.append(pub)
        elif res.get("error_code") == 429:
            wait = float(res.get("parameters", {}).get("retry_after", 2))
            await asyncio.sleep(wait + 0.5)
            res2 = await (tg.edit_message_caption(cid, mid, text, kb) if pub.get("has_photo") else _edit_html(cid, mid, text, kb))
            if res2.get("ok"):
                updated += 1
                alive_pubs.append(pub)
            elif not _is_gone_err(res2):
                alive_pubs.append(pub)
        elif not _is_gone_err(res):
            alive_pubs.append(pub)

    if poll_override is None and pub_list:
        if not alive_pubs:
            await db.delete_poll(poll_id, owner_id=owner_uid)
        elif len(alive_pubs) != len(pub_list):
            await db.update_published(poll_id, alive_pubs)
    return updated


async def refresh_owner_views(owner_uid: int) -> None:
    view = _panel_views.get(owner_uid)
    if not view:
        return
    mode, cid, mid = view
    poll = await db.get_active_poll(owner_uid)
    live_polls = await get_live_polls(owner_uid)
    if mode == "home":
        text = render_owner_text(poll, live_polls, bot_name=BOT_NAME, bot_username=BOT_USERNAME)
        kb = render_owner_keyboard(is_owner_user=is_owner(owner_uid))
    else:
        text = render_live_text(live_polls)
        kb = {
            "inline_keyboard": [
                [make_btn("🔄 ʀᴇꜰʀᴇꜱʜ", "m:live", style="primary"), make_btn("⏹ ꜱᴛᴏᴘ ᴠᴏᴛᴇ", "m:stop", style="danger")],
                [make_btn("⬅️ ʙᴀᴄᴋ", "m:home", style="primary")],
            ]
        }
    res = await _edit_html(cid, mid, text, kb)
    if not res.get("ok") and res.get("error_code") == 400:
        _panel_views.pop(owner_uid, None)


async def _debounced_refresh(poll_id: str) -> None:
    try:
        await asyncio.sleep(1.5)
        poll = await db.get_poll(poll_id)
        if not poll:
            return
        await refresh_poll_posts(poll_id)
        await refresh_owner_views(int(poll.get("owner_id", OWNER_ID)))
    finally:
        _refresh_tasks.pop(poll_id, None)


def schedule_refresh(poll_id: str) -> None:
    task = _refresh_tasks.get(poll_id)
    if task and not task.done():
        return
    _refresh_tasks[poll_id] = asyncio.create_task(_debounced_refresh(poll_id))


async def refresh_all_live_polls(owner_uid: int) -> None:
    for p in await get_live_polls(owner_uid):
        schedule_refresh(p["_id"])






# --- SEND WINNER POST START ---
from ui import contestant_display_name, render_group_winner_post_text, render_winner_post_text


def _rank_lbl(n: int) -> str:
    if 10 <= (n % 100) <= 20:
        suf = "ᴛʜ"
    else:
        suf = {1: "ꜱᴛ", 2: "ɴᴅ", 3: "ʀᴅ"}.get(n % 10, "ᴛʜ")
    return f"{n}{suf}"


def _msg_link(chat_id: int, message_id: int, username: str = "") -> str:
    uname = (username or "").strip().lstrip("@")
    mid = int(message_id or 0)
    if mid <= 0:
        return ""
    if uname:
        return f"https://t.me/{uname}/{mid}"
    cid_s = str(int(chat_id))
    if cid_s.startswith("-100") and len(cid_s) > 4:
        return f"https://t.me/c/{cid_s[4:]}/{mid}"
    return ""


async def _send_reply_html(
    chat_id: int,
    reply_to_mid: int | None,
    text: str,
    reply_markup: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "chat_id": int(chat_id),
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if reply_markup and reply_markup.get("inline_keyboard"):
        payload["reply_markup"] = reply_markup
    if reply_to_mid:
        payload["reply_parameters"] = {
            "message_id": int(reply_to_mid),
            "allow_sending_without_reply": True,
        }
    res = await asyncio.to_thread(_api_post_sync, "sendMessage", payload)
    if not res.get("ok") and res.get("error_code") == 429:
        wait = float((res.get("parameters") or {}).get("retry_after", 2))
        await asyncio.sleep(wait + 0.5)
        res = await asyncio.to_thread(_api_post_sync, "sendMessage", payload)
    low = str(res.get("description", "")).lower()
    if (
        not res.get("ok")
        and res.get("error_code") == 400
        and "reply_parameters" in payload
        and ("reply" in low or "message" in low)
    ):
        payload.pop("reply_parameters", None)
        res = await asyncio.to_thread(_api_post_sync, "sendMessage", payload)
    return res


async def _chat_meta_map() -> dict[int, dict[str, str]]:
    out: dict[int, dict[str, str]] = {}
    try:
        for r in await db.get_all_channel_records():
            cid = int(r["chat_id"])
            out[cid] = {
                "title": str(r.get("title") or r.get("username") or cid),
                "username": str(r.get("username") or "").strip().lstrip("@"),
            }
    except Exception:
        pass
    return out


async def send_winner_posts_ex(ended_poll: dict[str, Any]) -> dict[str, Any]:
    pub_list = list(ended_poll.get("published") or [])
    if not pub_list:
        return {"sent": 0, "winner_url": "", "result_url": ""}
    cmeta = await _chat_meta_map()
    sent = 0
    first_win_url = ""
    first_res_url = ""
    for pub in pub_list:
        cid = int(pub["chat_id"])
        mid = int(pub["message_id"])
        uname = (cmeta.get(cid) or {}).get("username", "")
        win_url = _msg_link(cid, mid, uname)
        if not first_win_url and win_url:
            first_win_url = win_url
        text = render_winner_post_text(ended_poll, winner_url=win_url)
        kb = {"inline_keyboard": [[make_btn("👁  ᴠɪᴇᴡ ᴡɪɴɴᴇʀ ᴘᴏꜱᴛ", url=win_url, style="success")]]} if win_url else None
        res = await _send_reply_html(cid, mid, text, reply_markup=kb)
        if res.get("ok"):
            sent += 1
            rmid = int((res.get("result") or {}).get("message_id") or 0)
            if not first_res_url and rmid:
                first_res_url = _msg_link(cid, rmid, uname)
        else:
            log.warning(
                "winner post failed in %s (%s): %s",
                cid,
                res.get("error_code"),
                res.get("description"),
            )
    if sent < len(pub_list):
        asyncio.create_task(send_log(
            "⚠️ <b>ᴡɪɴɴᴇʀ ᴘᴏꜱᴛ ᴘᴀʀᴛɪᴀʟ / ꜰᴀɪʟ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<blockquote>• ᴛɪᴛʟᴇ : <b>{html.escape(str(ended_poll.get('title', 'Poll')))}</b>\n"
            f"• ꜱᴇɴᴛ : {sent}/{len(pub_list)}\n"
            f"• ᴛɪᴍᴇ : {fmt_ist(int(time.time()))}</blockquote>"
        ))
    return {"sent": sent, "winner_url": first_win_url, "result_url": first_res_url}


async def send_winner_posts(ended_poll: dict[str, Any]) -> int:
    info = await send_winner_posts_ex(ended_poll)
    return int(info["sent"])


async def stop_single_poll_info(poll_id: str, owner_uid: int) -> dict[str, Any] | None:
    fresh = await db.get_poll(poll_id, owner_id=owner_uid)
    if not fresh:
        return None
    await db.sync_counts(poll_id)
    fresh = await db.get_poll(poll_id, owner_id=owner_uid)
    if not fresh:
        return None
    cands = fresh.get("candidates") or []
    top, winners = compute_winners(cands)
    ended_poll = dict(fresh)
    ended_poll["status"] = "ended"

    if not winners or top <= 0:
        wtext = "No votes"
        ended_poll["is_winner"] = False
        ended_poll["rank_label"] = "ℹ️ No votes (0)"
        ended_poll["winner_text"] = wtext
    elif len(cands) == 1:
        dname = contestant_display_name(fresh)
        wtext = f"ᴡɪɴɴᴇʀ : {dname} ({top})"
        ended_poll["is_winner"] = True
        ended_poll["winner_text"] = wtext
    else:
        lbl = "ᴡɪɴɴᴇʀ" if len(winners) == 1 else "ᴡɪɴɴᴇʀꜱ (ᴛɪᴇ)"
        joined = " & ".join(w["name"] for w in winners)
        wtext = f"{lbl} : {joined} ({top})"
        ended_poll["is_winner"] = True
        ended_poll["winner_text"] = wtext

    updated = await refresh_poll_posts(poll_id, poll_override=ended_poll)
    winfo = await send_winner_posts_ex(ended_poll)
    await db.delete_poll(poll_id, owner_id=owner_uid)
    return {
        "winner": wtext,
        "updated": updated,
        "title": fresh.get("title", "Poll"),
        "winner_url": winfo["winner_url"],
        "result_url": winfo["result_url"],
    }


async def stop_chat_polls(target_chat_id: int, owner_uid: int) -> dict[str, Any] | None:
    target_cid = int(target_chat_id)
    cmeta = await _chat_meta_map()
    cinfo = cmeta.get(target_cid) or {}
    ctitle = cinfo.get("title", "")
    cuname = cinfo.get("username", "")

    live_polls = await get_live_polls(owner_uid)
    entries: list[dict[str, Any]] = []

    for lp in live_polls:
        cands = lp.get("candidates") or []
        if len(cands) != 1:
            continue
        pub_match = [x for x in (lp.get("published") or []) if int(x.get("chat_id", 0)) == target_cid]
        if not pub_match:
            continue
        pid = lp["_id"]
        await db.sync_counts(pid)
        fresh = await db.get_poll(pid, owner_id=owner_uid)
        if not fresh:
            continue
        fcands = fresh.get("candidates") or []
        votes = sum(int(c.get("votes", 0)) for c in fcands)
        dname = contestant_display_name(fresh)
        mid = int(pub_match[0]["message_id"])
        entries.append({
            "poll_id": pid,
            "poll": fresh,
            "name": dname,
            "votes": votes,
            "pub": pub_match[0],
            "message_id": mid,
            "url": _msg_link(target_cid, mid, cuname),
        })

    if not entries:
        return None

    entries.sort(key=lambda x: (-int(x["votes"]), str(x["name"]).lower()))
    top = int(entries[0]["votes"])
    winners = [e for e in entries if top > 0 and int(e["votes"]) == top]
    tier = 0
    prev_v: int | None = None

    for e in entries:
        v = int(e["votes"])
        if prev_v is None or v < prev_v:
            tier += 1
        prev_v = v

        ended_poll = dict(e["poll"])
        ended_poll["status"] = "ended"
        ended_poll["published"] = [e["pub"]]

        if top > 0 and v == top:
            ended_poll["is_winner"] = True
            lbl = "ᴡɪɴɴᴇʀ" if len(winners) == 1 else "ᴡɪɴɴᴇʀ (ᴛɪᴇ)"
            ended_poll["winner_text"] = f"{lbl} : {e['name']} ({v})"
        elif top == 0:
            ended_poll["is_winner"] = False
            ended_poll["rank_label"] = "ℹ️ No votes (0)"
            ended_poll["winner_text"] = "No votes"
        else:
            badge = "🥈" if tier == 2 else ("🥉" if tier == 3 else "▫️")
            ended_poll["is_winner"] = False
            ended_poll["rank_label"] = f"{badge} {_rank_lbl(tier)} : {e['name']} ({v})"
            ended_poll["winner_text"] = ended_poll["rank_label"]

        await refresh_poll_posts(e["poll_id"], poll_override=ended_poll)

        remaining = [
            x for x in (e["poll"].get("published") or [])
            if int(x.get("chat_id", 0)) != target_cid
        ]
        if remaining:
            if hasattr(db, "update_published"):
                await db.update_published(e["poll_id"], remaining)
            else:
                await db.polls.update_one({"_id": e["poll_id"]}, {"$set": {"published": remaining}})
        else:
            await db.delete_poll(e["poll_id"], owner_id=owner_uid)

    res_text = render_group_winner_post_text(entries, chat_title=ctitle)
    res_rows: list[list[dict[str, Any]]] = []
    if len(winners) == 1 and winners[0]["url"]:
        res_rows.append([make_btn("👁  ᴠɪᴇᴡ ᴡɪɴɴᴇʀ ᴘᴏꜱᴛ", url=winners[0]["url"], style="success")])
    elif len(winners) > 1:
        for w in winners[:3]:
            if w["url"]:
                res_rows.append([make_btn(f"👁  ᴠɪᴇᴡ : {w['name'][:18]}", url=w["url"], style="success")])
    elif entries[0]["url"]:
        res_rows.append([make_btn("👁  ᴠɪᴇᴡ ᴘᴏꜱᴛ", url=entries[0]["url"], style="primary")])

    res_kb = {"inline_keyboard": res_rows} if res_rows else None
    reply_mid = int(winners[0]["message_id"]) if winners else int(entries[0]["message_id"])
    res = await _send_reply_html(target_cid, reply_mid, res_text, reply_markup=res_kb)
    rmid = int((res.get("result") or {}).get("message_id") or 0)
    result_url = _msg_link(target_cid, rmid, cuname) if res.get("ok") and rmid else ""
    winner_url = winners[0]["url"] if winners else entries[0]["url"]

    if winners:
        wjoined = " & ".join(w["name"] for w in winners[:5])
        wsummary = f"{wjoined} ({top})"
    else:
        wsummary = "No votes"

    asyncio.create_task(send_log(
        "🏁 <b>ɢɪᴠᴇᴀᴡᴀʏ ʀᴇꜱᴜʟᴛ ᴅᴇᴄʟᴀʀᴇᴅ</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        f"<blockquote>• ᴄʜᴀᴛ : <b>{html.escape(ctitle or str(target_cid))}</b>\n"
        f"• ᴘᴏꜱᴛꜱ : <b>{len(entries)}</b>\n"
        f"• ᴡɪɴɴᴇʀ : <b>{html.escape(wsummary)}</b>\n"
        f"• ʀᴇꜱᴜʟᴛ ᴘᴏꜱᴛ : {'✅' if res.get('ok') else '❌'}\n"
        f"• ᴛɪᴍᴇ : {fmt_ist(int(time.time()))}</blockquote>"
    ))
    return {
        "count": len(entries),
        "winner": wsummary,
        "chat_title": ctitle or str(target_cid),
        "posted": bool(res.get("ok")),
        "winner_url": winner_url,
        "result_url": result_url,
    }


async def show_stop_menu(chat_id: int, user_id: int, msg_id: int) -> None:
    _panel_views.pop(user_id, None)
    await prune_dead_live_polls(user_id, force=True)
    live_polls = await get_live_polls(user_id)
    if not live_polls:
        await _edit_html(
            chat_id,
            msg_id,
            "Abhi koi live voting nahi chal rahi hai.",
            {"inline_keyboard": [[make_btn("⬅️ ʙᴀᴄᴋ", "m:home", style="primary")]]},
        )
        return

    chat_groups: dict[int, list[dict[str, Any]]] = {}
    for lp in live_polls:
        if len(lp.get("candidates") or []) != 1:
            continue
        seen_cids: set[int] = set()
        for pub in (lp.get("published") or []):
            cid = int(pub.get("chat_id", 0))
            if cid and cid not in seen_cids:
                seen_cids.add(cid)
                chat_groups.setdefault(cid, []).append(lp)

    multi_chats = {cid: ps for cid, ps in chat_groups.items() if len(ps) >= 2}
    cmeta = await _chat_meta_map()
    rows: list[list[dict[str, Any]]] = []

    for cid, ps in multi_chats.items():
        ctitle = (cmeta.get(cid) or {}).get("title", str(cid))[:20]
        rows.append([make_btn(f"🏆 ꜱᴛᴏᴘ {ctitle} ({len(ps)}) • 1 ᴡɪɴɴᴇʀ", f"stgrp:{cid}", style="success")])

    if len(multi_chats) >= 2:
        rows.append([make_btn("🔥 ꜱᴛᴏᴘ ᴀʟʟ & ᴡɪɴɴᴇʀ", "stgrp_all", style="danger")])

    for lp in live_polls[:25]:
        dname = contestant_display_name(lp)[:22]
        tot = sum(int(c.get("votes", 0)) for c in (lp.get("candidates") or []))
        rows.append([make_btn(f"⏹ {dname} ({tot}v)", f"st1:{lp['_id']}", style="danger")])

    rows.append([make_btn("⬅️ ʙᴀᴄᴋ", "m:home", style="primary")])

    if multi_chats:
        note = "<i>Ek channel mein 2+ posts chal rahe hain — upar wala <b>🏆 STOP ... • 1 WINNER</b> dabao taaki sabse zyada vote wala hi winner bane!</i>"
    else:
        note = "<i>Kaun si voting stop karni hai?</i>"
    await _edit_html(
        chat_id,
        msg_id,
        f"⏹ <b>ꜱᴛᴏᴘ ᴠᴏᴛᴇ</b>\n━━━━━━━━━━━━━━━━━━━━━━\n{note}",
        {"inline_keyboard": rows},
    )
# --- SEND WINNER POST END ---


async def stop_single_poll(poll_id: str, owner_uid: int) -> tuple[str, int, str] | None:
    info = await stop_single_poll_info(poll_id, owner_uid)
    if not info:
        return None
    return info["winner"], info["updated"], info["title"]

async def _send_copy_with_retry(target_id: int, from_chat_id: int, message_id: int) -> dict[str, Any]:
    res = await _copy_message(target_id, from_chat_id, message_id)
    if res.get("error_code") == 429:
        wait = float(res.get("parameters", {}).get("retry_after", 2))
        await asyncio.sleep(wait + 0.5)
        res = await _copy_message(target_id, from_chat_id, message_id)
    return res


async def _run_broadcast(
    notify_chat_id: int,
    status_msg_id: int,
    from_chat_id: int,
    src_msg_id: int,
    target: str,
) -> None:
    global _broadcast_running, _broadcast_cancel, _last_bc_failed
    _broadcast_running = True
    _broadcast_cancel = False
    _last_bc_failed = []
    u_ok = u_fail = u_blocked = 0
    c_ok = c_fail = c_dead = 0
    g_ok = g_fail = g_dead = 0
    failed_chats: list[dict[str, Any]] = []
    cancelled = False
    last_edit = 0.0

    try:
        gcfg = await db.get_global()
        exclude_cid = gcfg.get("log_chat_id")
        user_ids = await db.get_broadcast_user_ids() if target in ("users", "all") else []
        chan_recs = await db.get_all_broadcast_channels(exclude_cid, "channel") if target in ("channels", "all") else []
        group_recs = await db.get_all_broadcast_channels(exclude_cid, "group") if target in ("groups", "all") else []
        total = len(user_ids) + len(chan_recs) + len(group_recs)
        done = 0

        async def push_live(force: bool = False) -> None:
            nonlocal last_edit
            now = time.monotonic()
            if not force and (now - last_edit) < 1.5:
                return
            last_edit = now
            txt = render_bc_progress_text(
                target, done, total,
                u_ok, u_blocked, u_fail,
                c_ok, c_dead, c_fail,
                g_ok, g_dead, g_fail,
                failed_chats, False, False,
            )
            kb = {"inline_keyboard": [[make_btn("🛑 ꜱᴛᴏᴘ ʙʀᴏᴀᴅᴄᴀꜱᴛ", "oc:bccancel", style="danger")]]}
            await _edit_html(notify_chat_id, status_msg_id, txt, kb)

        await push_live(force=True)

        for uid in user_ids:
            if _broadcast_cancel:
                cancelled = True
                break
            res = await _send_copy_with_retry(uid, from_chat_id, src_msg_id)
            if res.get("ok"):
                u_ok += 1
            else:
                desc = str(res.get("description", "")).lower()
                if res.get("error_code") == 403 or "blocked" in desc or "deactivated" in desc:
                    u_blocked += 1
                    await db.set_user_blocked(uid, True)
                else:
                    u_fail += 1
            done += 1
            await push_live(force=False)
            await asyncio.sleep(0.06)

        for kind, recs in (("channel", chan_recs), ("group", group_recs)):
            if cancelled:
                break
            for ch in recs:
                if _broadcast_cancel:
                    cancelled = True
                    break
                cid = int(ch["chat_id"])
                res = await _send_copy_with_retry(cid, from_chat_id, src_msg_id)
                if res.get("ok"):
                    if kind == "channel":
                        c_ok += 1
                    else:
                        g_ok += 1
                else:
                    reason, is_dead = _friendly_err(res)
                    ref = f"@{ch['username']}" if ch.get("username") else str(cid)
                    failed_chats.append({
                        "title": ch.get("title") or str(cid),
                        "ref": ref,
                        "reason": reason,
                        "dead": is_dead,
                        "kind": kind,
                    })
                    if is_dead:
                        await db.mark_bot_chat_status(cid, "left")
                        if kind == "channel":
                            c_dead += 1
                        else:
                            g_dead += 1
                    else:
                        if kind == "channel":
                            c_fail += 1
                        else:
                            g_fail += 1
                done += 1
                await push_live(force=False)
                await asyncio.sleep(0.08)

        _last_bc_failed = list(failed_chats)
        final_txt = render_bc_progress_text(
            target, done, total,
            u_ok, u_blocked, u_fail,
            c_ok, c_dead, c_fail,
            g_ok, g_dead, g_fail,
            failed_chats, cancelled, True,
        )
        rows: list[list[dict[str, Any]]] = []
        if failed_chats and target != "users":
            rows.append([make_btn(f"❌ ᴠɪᴇᴡ ꜰᴀɪʟᴇᴅ ({len(failed_chats)})", "oc:bcfailed:0", style="danger")])
        rows.append([make_btn("⬅️ ᴏᴡɴᴇʀ ᴄᴏɴᴛʀᴏʟ", "oc:home", style="primary")])
        await _edit_html(notify_chat_id, status_msg_id, final_txt, {"inline_keyboard": rows})
    except Exception:
        log.exception("Broadcast error")
        await _send_html(notify_chat_id, "⚠️ <b>ʙʀᴏᴀᴅᴄᴀꜱᴛ ᴍᴇɪɴ ᴇʀʀᴏʀ ᴀᴀ ɢᴀʏᴀ.</b>")
    finally:
        _broadcast_running = False
        _broadcast_cancel = False


def _extract_chat_ref(msg: dict[str, Any]) -> int | str | None:
    origin = msg.get("forward_origin")
    if isinstance(origin, dict):
        if origin.get("type") == "channel" and isinstance(origin.get("chat"), dict):
            if "id" in origin["chat"]:
                return int(origin["chat"]["id"])
        if origin.get("type") == "chat" and isinstance(origin.get("sender_chat"), dict):
            if "id" in origin["sender_chat"]:
                return int(origin["sender_chat"]["id"])
    fchat = msg.get("forward_from_chat")
    if isinstance(fchat, dict) and "id" in fchat:
        return int(fchat["id"])
    text = (msg.get("text") or "").strip()
    if not text:
        return None
    if text.startswith("@"):
        return text.split()[0]
    if text.lstrip("-").isdigit():
        return int(text)
    m = re.search(r"t\.me/([A-Za-z0-9_]{4,})", text)
    if m:
        return f"@{m.group(1)}"
    return None


def _extract_link(text: str) -> str | None:
    t = text.strip()
    if not t or " " in t:
        return None
    if t.startswith("t.me/"):
        t = "https://" + t
    if t.startswith("https://") or t.startswith("http://"):
        return t
    return None


def _extract_emoji(msg: dict[str, Any]) -> tuple[str, str] | None:
    for key in ("entities", "caption_entities"):
        for ent in msg.get(key) or []:
            if ent.get("type") == "custom_emoji" and ent.get("custom_emoji_id"):
                return ("custom", str(ent["custom_emoji_id"]))
    text = (msg.get("text") or "").strip()
    if not text:
        return None
    if text.lower() == "random":
        return ("text", random.choice(RANDOM_EMOJIS))
    if text.isdigit() and len(text) >= 10:
        return ("custom", text)
    if len(text) <= 12 and " " not in text and not text.isascii():
        return ("text", text)
    return None


def _build_post_link(chat: dict[str, Any] | None, chat_id: int, message_id: int) -> str | None:
    username = chat.get("username") if chat else None
    if username:
        return f"https://t.me/{username}/{message_id}"
    s = str(chat_id)
    if s.startswith("-100"):
        return f"https://t.me/c/{s[4:]}/{message_id}"
    return None


async def handle_message(msg: dict[str, Any]) -> None:
    chat = msg.get("chat", {})
    if chat.get("type") != "private":
        return
    from_user = msg.get("from") or {}
    user_id = int(from_user.get("id", 0))
    chat_id = int(chat.get("id", 0))
    if not user_id or not chat_id:
        return
    text = (msg.get("text") or "").strip()

    is_new, is_revisit = await db.upsert_user(user_id, from_user.get("first_name", "User"), from_user.get("username"))

    if text.startswith("/start") or text.startswith("/panel"):
        await db.clear_state(user_id)
        asyncio.create_task(notify_user_start(from_user, is_new, is_revisit))
        if not await ensure_bot_join(chat_id, user_id):
            return
        await send_panel(chat_id, user_id)
        return

    if is_new:
        asyncio.create_task(notify_user_start(from_user, True, False))

    if not await ensure_bot_join(chat_id, user_id):
        return

    st = await db.get_state(user_id)
    if text.startswith("/cancel"):
        prev = (st or {}).get("action", "")
        await db.clear_state(user_id)
        if is_owner(user_id) and (prev.startswith("ofj_") or prev.startswith("olg_") or prev.startswith("bc_")):
            await show_oc_home(chat_id, user_id)
        else:
            await send_panel(chat_id, user_id)
        return

    if not st:
        await send_panel(chat_id, user_id)
        return

    action = st.get("action", "")

    if action == "ofj_chat" and is_owner(user_id):
        ref = _extract_chat_ref(msg)
        if ref is None:
            await _send_html(chat_id, "<code>@username</code>, <code>-100...</code> ID bhejo ya post forward karo (cancel: /cancel).")
            return
        info = await tg.get_chat(ref)
        if not info:
            await _send_html(chat_id, "❌ Chat nahi mila. Bot ko us channel/group mein Admin/Member banao.")
            return
        cid = int(info["id"])
        bm = await tg.get_chat_member(cid, BOT_ID)
        bst = bm.get("status", "") if bm else ""
        warn = ""
        if bst not in ("administrator", "creator", "member"):
            warn = "\n⚠️ <b>Warning:</b> Bot Admin/Member nahi hai — verify fail ho sakta hai!"
        elif bst == "administrator" and not bool(bm.get("can_invite_users", False)):
            warn = "\n⚠️ <b>Request Link Note:</b> Bot ko <b>Invite Users via Link</b> permission ON karo, tabhi request link auto verify hoga."
        old_fj_cid = (await db.get_global()).get("bot_fj_chat_id")
        if old_fj_cid and int(old_fj_cid) != cid:
            await db.clear_join_requests(int(old_fj_cid))
        fields = {
            "bot_fj_chat_id": cid,
            "bot_fj_title": info.get("title") or info.get("username") or str(cid),
            "bot_fj_username": info.get("username") or "",
            "bot_fj_enabled": True,
        }
        await db.set_global(fields)
        await db.clear_state(user_id)
        await _send_html(chat_id, f"✅ Force Join Chat set: <b>{html.escape(fields['bot_fj_title'])}</b>{warn}")
        await show_oc_home(chat_id, user_id)
        return

    if action == "ofj_link" and is_owner(user_id):
        link = _extract_link(text)
        if not link:
            await _send_html(chat_id, "Valid link bhejo, jaise <code>https://t.me/+xxxx</code>.")
            return
        await db.set_global({"bot_fj_link": link})
        await db.clear_state(user_id)
        await _send_html(chat_id, f"✅ Force Join Link set:\n<code>{html.escape(link)}</code>")
        await show_oc_home(chat_id, user_id)
        return

    if action == "olg_chat" and is_owner(user_id):
        ref = _extract_chat_ref(msg)
        if ref is None:
            await _send_html(chat_id, "Log Group/Channel ka <code>-100...</code> ID, <code>@username</code> bhejo ya post forward karo (cancel: /cancel).")
            return
        info = await tg.get_chat(ref)
        if not info:
            await _send_html(chat_id, "❌ Group/Channel nahi mila. Bot ko us group mein add/admin banao.")
            return
        cid = int(info["id"])
        title = info.get("title") or info.get("username") or str(cid)
        test_res = await _send_html(
            cid,
            f"✅ <b>ʟᴏɢ ɢʀᴏᴜᴘ ᴄᴏɴɴᴇᴄᴛᴇᴅ</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<blockquote>• ɢʀᴏᴜᴘ : <b>{html.escape(title)}</b>\n"
            f"• ᴛɪᴍᴇ : {fmt_ist(int(time.time()))}</blockquote>",
        )
        if not test_res.get("ok"):
            await _send_html(chat_id, f"❌ Test message fail: <code>{html.escape(str(test_res.get('description', 'Error')))}</code>\nBot ko Send Messages permission do.")
            return
        await db.set_global({
            "log_chat_id": cid,
            "log_chat_title": title,
            "log_chat_username": info.get("username") or "",
            "log_enabled": True,
        })
        await db.clear_state(user_id)
        await _send_html(chat_id, f"✅ Log Group save ho gaya: <b>{html.escape(title)}</b>")
        await show_oc_log(chat_id)
        return

    if action == "bc_compose" and is_owner(user_id):
        target = (st.get("data") or {}).get("target", "users")
        src_mid = int(msg["message_id"])
        await db.set_state(user_id, "bc_confirm", {"target": target, "from_chat_id": chat_id, "message_id": src_mid})
        gcfg = await db.get_global()
        ex_cid = gcfg.get("log_chat_id")
        lines = ["📢 <b>ʙʀᴏᴀᴅᴄᴀꜱᴛ ʀᴇᴀᴅʏ</b>", "━━━━━━━━━━━━━━━━━━━━━━"]
        detail = []
        if target in ("users", "all"):
            detail.append(f"👥 ᴜꜱᴇʀꜱ : <b>{len(await db.get_broadcast_user_ids())}</b>")
        if target in ("channels", "all"):
            detail.append(f"📢 ᴄʜᴀɴɴᴇʟꜱ : <b>{len(await db.get_all_broadcast_channels(ex_cid, 'channel'))}</b>")
        if target in ("groups", "all"):
            detail.append(f"🏘 ɢʀᴏᴜᴘꜱ : <b>{len(await db.get_all_broadcast_channels(ex_cid, 'group'))}</b>")
        lines.append("<blockquote>" + "\n".join(detail) + "</blockquote>")
        lines.append("ᴜᴘᴀʀ ᴡᴀʟᴀ ᴍᴇꜱꜱᴀɢᴇ ʙʜᴇᴊ ᴅᴇɪɴ?")
        kb = {
            "inline_keyboard": [
                [make_btn("✅ ᴄᴏɴꜰɪʀᴍ & ꜱᴇɴᴅ", "bc:send", style="success"), make_btn("❌ ᴄᴀɴᴄᴇʟ", "bc:cancel", style="danger")]
            ]
        }
        await _send_html(chat_id, "\n".join(lines), kb)
        return

    poll = await db.get_active_poll(user_id)

    if action == "new_poll":
        if not text:
            await _send_html(chat_id, "Poll ka title bhejo (cancel: /cancel).")
            return
        new_p = await db.create_poll(user_id, text)
        await db.update_poll(new_p["_id"], {"tagline": random.choice(TAGLINES)}, owner_id=user_id)
        await db.clear_state(user_id)
        asyncio.create_task(send_log(
            "📝 <b>ɴᴇᴡ ɢɪᴠᴇᴀᴡᴀʏ ᴄʀᴇᴀᴛᴇᴅ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<blockquote>• ʙʏ : {_user_tag(from_user, user_id)}\n"
            f"• ᴛɪᴛʟᴇ : <b>{html.escape(new_p['title'])}</b>\n"
            f"• ᴘᴏʟʟ ɪᴅ : <code>{new_p['_id']}</code>\n"
            f"• ᴛɪᴍᴇ : {fmt_ist(int(time.time()))}</blockquote>"
        ))
        await _send_html(chat_id, f"✅ ᴘᴏʟʟ ʙᴀɴᴀ: <b>{html.escape(new_p['title'])}</b>\nᴀʙ ꜱᴇᴇᴅʜᴀ <b>ꜱᴇɴᴅ ᴘᴏꜱᴛ</b> ᴅᴀʙᴀᴏ (ᴀᴜᴛᴏ <b>Vote</b>), ʏᴀ <b>ᴠᴏᴛᴇ ʙᴜᴛᴛᴏɴ ɴᴀᴍᴇ</b> ꜱᴇᴛ ᴋᴀʀᴏ.")
        await send_panel(chat_id, user_id)
        return

    if action == "add_chat":
        ref = _extract_chat_ref(msg)
        if ref is None:
            await _send_html(chat_id, "Channel ya Group ka <code>@username</code>, <code>-100...</code> ID bhejo ya post forward karo.")
            return
        info = await tg.get_chat(ref)
        if not info:
            await _send_html(chat_id, "❌ Chat nahi mila. Bot ko wahan Admin banao.")
            return
        cid = int(info["id"])
        ctype = info.get("type", "channel")
        is_grp = ctype in ("group", "supergroup")
        bm = await tg.get_chat_member(cid, BOT_ID)
        bstatus = bm.get("status", "") if bm else ""
        if bstatus not in ("administrator", "creator"):
            await _send_html(chat_id, "⚠️ Bot is chat mein Admin nahi hai.")
            return
        can_post = True if is_grp else (bstatus == "creator" or bool(bm.get("can_post_messages", False)))
        if not can_post:
            await _send_html(chat_id, "⚠️ <b>Post Messages</b> permission ON karo.")
            return
        if not is_owner(user_id):
            um = await tg.get_chat_member(cid, user_id)
            ustatus = um.get("status", "") if um else ""
            if ustatus not in ("administrator", "creator"):
                await _send_html(chat_id, "⚠️ Aap is channel/group ke Admin ya Owner nahi ho. Sirf apna channel/group add karo.")
                return
        title = info.get("title") or info.get("username") or str(cid)
        await db.save_chat(user_id, cid, title, info.get("username"), ctype)
        await db.upsert_bot_chat(
            cid, title, info.get("username"), ctype, user_id, bstatus, can_post,
            from_user.get("first_name", ""), from_user.get("username"),
        )
        await db.clear_state(user_id)
        c_ref = f"@{info['username']}" if info.get("username") else str(cid)
        k_icon = "🏘" if is_grp else "📢"
        k_name = "ɢʀᴏᴜᴘ" if is_grp else "ᴄʜᴀɴɴᴇʟ"
        asyncio.create_task(send_log(
            f"{k_icon} <b>{k_name} ꜱᴀᴠᴇᴅ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<blockquote>• ʙʏ : {_user_tag(from_user, user_id)}\n"
            f"• ᴄʜᴀᴛ : <b>{html.escape(title)}</b> (<code>{html.escape(c_ref)}</code>)\n"
            f"• ᴛʏᴘᴇ : {html.escape(ctype)}\n"
            f"• ᴛɪᴍᴇ : {fmt_ist(int(time.time()))}</blockquote>"
        ))
        await _send_html(chat_id, f"✅ {k_icon} ꜱᴀᴠᴇᴅ: <b>{html.escape(title)}</b>")
        await send_panel(chat_id, user_id)
        return

    if action == "edit_vote_emoji":
        if text.lower() == "clear":
            await db.set_user_cfg(user_id, {"vote_emoji_text": "", "vote_emoji_id": ""})
            await db.clear_state(user_id)
            await refresh_all_live_polls(user_id)
            await _send_html(chat_id, "✅ Emoji hata diya.")
            await send_panel(chat_id, user_id)
            return
        parsed = _extract_emoji(msg)
        if not parsed:
            await _send_html(chat_id, "Koi normal emoji bhejo (jaise 🔥), <code>random</code> likho, ya <code>clear</code>.")
            return
        kind, val = parsed
        if kind == "custom":
            await db.set_user_cfg(user_id, {"vote_emoji_id": val, "vote_emoji_text": ""})
            shown = f"Custom ID: {val}"
        else:
            await db.set_user_cfg(user_id, {"vote_emoji_text": val, "vote_emoji_id": ""})
            shown = val
        await db.clear_state(user_id)
        await refresh_all_live_polls(user_id)
        await _send_html(chat_id, f"✅ Emoji set: <b>{html.escape(shown)}</b>")
        await send_panel(chat_id, user_id)
        return

    if not poll:
        await db.clear_state(user_id)
        await send_panel(chat_id, user_id)
        return

    if action == "add_candidates":
        if not text:
            await _send_html(chat_id, "Button naam bhejo (jaise <code>Vote</code> ya <code>Rocky</code>), ya <code>skip</code> likho.")
            return
        if text.lower() in ("skip", "/skip"):
            if not poll.get("candidates"):
                await db.upsert_candidate(poll["_id"], 1, "Vote", owner_id=user_id)
                reply_txt = '✅ Default <b>Vote</b> button set hai. Ab <b>Send Post</b> dabao.'
            else:
                reply_txt = '✅ Existing buttons rakhe gaye. Ab <b>Send Post</b> dabao.'
            await db.clear_state(user_id)
            await _send_html(chat_id, reply_txt)
            await send_panel(chat_id, user_id)
            return
        existing_slots = {int(c["slot"]) for c in poll.get("candidates", [])}
        next_slot = max(existing_slots, default=0) + 1
        added = 0
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            m = re.match(r"^\s*(\d+)\s*[-:|.)]\s*(.+?)\s*$", line)
            if m:
                slot, name = int(m.group(1)), m.group(2).strip()
            else:
                slot = next_slot
                while slot in existing_slots:
                    slot += 1
                name = line
            if slot <= 0 or not name:
                continue
            await db.upsert_candidate(poll["_id"], slot, name, owner_id=user_id)
            existing_slots.add(slot)
            next_slot = slot + 1
            added += 1
        await db.clear_state(user_id)
        if poll.get("status") == "live":
            schedule_refresh(poll["_id"])
        await _send_html(chat_id, f"✅ {added} vote button set ho gaya.")
        await send_panel(chat_id, user_id)
        return


async def handle_owner_callback(cq_id: str, user_id: int, chat_id: int, msg_id: int, data: str) -> None:
    if not is_owner(user_id):
        await tg.answer_callback(cq_id, "Sirf Main Owner ke liye.", show_alert=True)
        return

    if data == "oc:home":
        await db.clear_state(user_id)
        await tg.answer_callback(cq_id)
        await show_oc_home(chat_id, user_id, msg_id)
        return

    if data == "oc:stats":
        await tg.answer_callback(cq_id)
        await show_oc_stats(chat_id, msg_id)
        return

    if data.startswith("oc:users:"):
        await tg.answer_callback(cq_id)
        await show_oc_users(chat_id, int(data.split(":")[2]), msg_id)
        return

    if data.startswith("oc:chans:"):
        await tg.answer_callback(cq_id)
        await show_oc_chats(chat_id, "channel", int(data.split(":")[2]), msg_id)
        return

    if data.startswith("oc:groups:"):
        await tg.answer_callback(cq_id)
        await show_oc_chats(chat_id, "group", int(data.split(":")[2]), msg_id)
        return

    if data.startswith("oc:u:"):
        parts = data.split(":")
        await tg.answer_callback(cq_id)
        await show_oc_user_detail(chat_id, int(parts[2]), int(parts[3]), msg_id)
        return

    if data.startswith("oc:p:"):
        pid = data.split(":", 2)[2]
        p = await db.get_poll(pid)
        if not p:
            await tg.answer_callback(cq_id, "Poll nahi mila.", show_alert=True)
            return
        await tg.answer_callback(cq_id)
        cands = sorted(p.get("candidates", []), key=lambda x: (-int(x.get("votes", 0)), int(x["slot"])))
        tot = sum(int(c.get("votes", 0)) for c in cands)
        lines = [
            f"🗳 <b>{html.escape(p['title'])}</b>",
            "━━━━━━━━━━━━━━━━━━━━━━",
            f"• ʙʏ ᴜꜱᴇʀ : <code>{p.get('owner_id')}</code>",
            f"• ꜱᴛᴀᴛᴜꜱ : <b>{html.escape(p.get('status', 'draft').upper())}</b>  •  ᴠᴏᴛᴇꜱ : <b>{tot}</b>",
        ]
        if cands:
            lines.append("\n<b>ᴄᴀɴᴅɪᴅᴀᴛᴇꜱ :</b>")
            for c in cands[:15]:
                lines.append(f"  • {html.escape(c['name'])}: <b>{int(c.get('votes', 0))}</b>")
        rows: list[list[dict[str, Any]]] = []
        for pub in p.get("published", [])[:3]:
            link = _build_post_link(None, int(pub["chat_id"]), int(pub["message_id"]))
            if link:
                rows.append([make_btn(f"🔗 ᴘᴏꜱᴛ ({pub['chat_id']})", url=link, style="primary")])
        rows.append([make_btn("🗑 ᴅᴇʟᴇᴛᴇ ᴘᴏʟʟ", f"oc:dpask:{pid}", style="danger")])
        rows.append([make_btn("⬅️ ᴜꜱᴇʀ ᴅᴇᴛᴀɪʟ", f"oc:u:{p.get('owner_id', 0)}:0", style="primary")])
        await _edit_html(chat_id, msg_id, "\n".join(lines)[:3950], {"inline_keyboard": rows})
        return

    if data.startswith("oc:dpask:"):
        pid = data.split(":", 2)[2]
        p = await db.get_poll(pid)
        if not p:
            await tg.answer_callback(cq_id, "Poll nahi mila.", show_alert=True)
            return
        await tg.answer_callback(cq_id)
        kb = {"inline_keyboard": [[make_btn("✅ ʜᴀᴀɴ ᴅᴇʟᴇᴛᴇ", f"oc:dpok:{pid}", style="danger"), make_btn("ᴄᴀɴᴄᴇʟ", f"oc:p:{pid}")]]}
        await _edit_html(chat_id, msg_id, f"User <code>{p.get('owner_id')}</code> ka poll <b>{html.escape(p['title'])}</b> delete karein?", kb)
        return

    if data.startswith("oc:dpok:"):
        pid = data.split(":", 2)[2]
        p = await db.get_poll(pid)
        if not p:
            await tg.answer_callback(cq_id, "Already deleted.", show_alert=True)
            await show_oc_stats(chat_id, msg_id)
            return
        for pub in p.get("published", []):
            await _delete_msg(pub["chat_id"], pub["message_id"])
        oid = int(p.get("owner_id", 0))
        await db.delete_poll(pid, owner_id=None)
        if oid:
            await refresh_owner_views(oid)
        await tg.answer_callback(cq_id, "Deleted!")
        await _edit_html(
            chat_id, msg_id,
            f"✅ <b>{html.escape(p['title'])}</b> delete ho gaya.",
            {"inline_keyboard": [[make_btn("⬅️ ᴜꜱᴇʀ ᴅᴇᴛᴀɪʟ", f"oc:u:{oid}:0", style="primary")]]},
        )
        return

    if data == "oc:log":
        await tg.answer_callback(cq_id)
        await show_oc_log(chat_id, msg_id)
        return

    if data == "olg:set":
        await db.set_state(user_id, "olg_chat")
        await tg.answer_callback(cq_id)
        await _edit_html(
            chat_id, msg_id,
            "📋 <b>ꜱᴇᴛ ʟᴏɢ ɢʀᴏᴜᴘ</b>\n━━━━━━━━━━━━━━━━━━━━━━\n"
            "Log Group/Channel ka <code>-100...</code> ID, <code>@username</code> bhejo ya post forward karo.",
            {"inline_keyboard": [[make_btn("❌ ᴄᴀɴᴄᴇʟ", "oc:log", style="danger")]]},
        )
        return

    if data == "olg:toggle":
        gcfg = await db.get_global()
        if not gcfg.get("log_chat_id") and not gcfg.get("log_enabled"):
            await tg.answer_callback(cq_id, "Pehle Log Group ID set karo!", show_alert=True)
            return
        new_val = not bool(gcfg.get("log_enabled", False))
        await db.set_global({"log_enabled": new_val})
        await tg.answer_callback(cq_id, "Log Group ON" if new_val else "Log Group OFF")
        await show_oc_log(chat_id, msg_id)
        return

    if data == "olg:test":
        gcfg = await db.get_global()
        lcid = gcfg.get("log_chat_id")
        if not lcid:
            await tg.answer_callback(cq_id, "Pehle Log Group ID set karo!", show_alert=True)
            return
        res = await _send_html(int(lcid), f"🔔 <b>ᴛᴇꜱᴛ ʟᴏɢ</b>\n{fmt_ist(int(time.time()))}")
        if res.get("ok"):
            await tg.answer_callback(cq_id, "✅ Test log sent!", show_alert=False)
        else:
            await tg.answer_callback(cq_id, f"Fail: {str(res.get('description', ''))[:60]}", show_alert=True)
        return

    if data == "olg:clear":
        await db.set_global({"log_enabled": False, "log_chat_id": None, "log_chat_title": "", "log_chat_username": ""})
        await tg.answer_callback(cq_id, "Log Group cleared!")
        await show_oc_log(chat_id, msg_id)
        return

    if data == "ofj:chat":
        await db.set_state(user_id, "ofj_chat")
        await tg.answer_callback(cq_id)
        await _edit_html(
            chat_id, msg_id,
            "🔒 <b>ꜱᴇᴛ ꜰᴏʀᴄᴇ ᴊᴏɪɴ ᴄʜᴀᴛ</b>\n━━━━━━━━━━━━━━━━━━━━━━\n"
            "Force Join channel/group ka <code>@username</code>, <code>-100...</code> ID bhejo ya post forward karo.",
            {"inline_keyboard": [[make_btn("❌ ᴄᴀɴᴄᴇʟ", "oc:home", style="danger")]]},
        )
        return

    if data == "ofj:link":
        await db.set_state(user_id, "ofj_link")
        await tg.answer_callback(cq_id)
        await _edit_html(
            chat_id, msg_id,
            "🔗 <b>ꜱᴇᴛ ꜰᴏʀᴄᴇ ᴊᴏɪɴ ʟɪɴᴋ</b>\n━━━━━━━━━━━━━━━━━━━━━━\n"
            "Invite link bhejo, jaise <code>https://t.me/+xxxx</code>.",
            {"inline_keyboard": [[make_btn("❌ ᴄᴀɴᴄᴇʟ", "oc:home", style="danger")]]},
        )
        return

    if data == "ofj:toggle":
        gcfg = await db.get_global()
        if not gcfg.get("bot_fj_chat_id") and not gcfg.get("bot_fj_enabled"):
            await tg.answer_callback(cq_id, "Pehle Set FJ Chat se channel set karo!", show_alert=True)
            return
        new_val = not bool(gcfg.get("bot_fj_enabled", False))
        await db.set_global({"bot_fj_enabled": new_val})
        await tg.answer_callback(cq_id, "Force Join ON" if new_val else "Force Join OFF")
        await show_oc_home(chat_id, user_id, msg_id)
        return

    if data == "ofj:clear":
        await db.set_global({"bot_fj_enabled": False, "bot_fj_chat_id": None, "bot_fj_title": "", "bot_fj_username": "", "bot_fj_link": ""})
        await db.clear_join_requests()
        await tg.answer_callback(cq_id, "Force Join cleared!")
        await show_oc_home(chat_id, user_id, msg_id)
        return

    if data == "ofj:clrreq":
        gcfg = await db.get_global()
        fj_cid = gcfg.get("bot_fj_chat_id")
        n = await db.clear_join_requests(int(fj_cid) if fj_cid else None)
        await tg.answer_callback(cq_id, f"Cleared {n} pending req(s)!", show_alert=False)
        await show_oc_home(chat_id, user_id, msg_id)
        return

    if data == "oc:bc":
        if _broadcast_running:
            await tg.answer_callback(cq_id, "Ek broadcast already chal raha hai!", show_alert=True)
            return
        await db.clear_state(user_id)
        await tg.answer_callback(cq_id)
        gcfg = await db.get_global()
        ex_cid = gcfg.get("log_chat_id")
        u_cnt = len(await db.get_broadcast_user_ids())
        c_cnt = len(await db.get_all_broadcast_channels(ex_cid, "channel"))
        g_cnt = len(await db.get_all_broadcast_channels(ex_cid, "group"))
        kb = {
            "inline_keyboard": [
                [make_btn(f"👤 ᴜꜱᴇʀꜱ ʙʀᴏᴀᴅᴄᴀꜱᴛ ({u_cnt})", "bc:users", style="primary")],
                [make_btn(f"📢 ᴄʜᴀɴɴᴇʟꜱ ʙʀᴏᴀᴅᴄᴀꜱᴛ ({c_cnt})", "bc:chans", style="success")],
                [make_btn(f"🏘 ɢʀᴏᴜᴘꜱ ʙʀᴏᴀᴅᴄᴀꜱᴛ ({g_cnt})", "bc:groups", style="primary")],
                [make_btn("🔥 ʙʀᴏᴀᴅᴄᴀꜱᴛ ᴀʟʟ (ꜱᴀʙ)", "bc:all", style="danger")],
                [make_btn("⬅️ ᴏᴡɴᴇʀ ᴄᴏɴᴛʀᴏʟ", "oc:home")],
            ]
        }
        await _edit_html(chat_id, msg_id, "📢 <b>ʙʀᴏᴀᴅᴄᴀꜱᴛ ᴛᴀʀɢᴇᴛ ᴄʜᴜɴᴏ :</b>", kb)
        return

    if data in ("bc:users", "bc:chans", "bc:groups", "bc:all"):
        if _broadcast_running:
            await tg.answer_callback(cq_id, "Ek broadcast already chal raha hai!", show_alert=True)
            return
        tmap = {"bc:users": ("users", "👤 Users Only"), "bc:chans": ("channels", "📢 Channels Only"), "bc:groups": ("groups", "🏘 Groups Only"), "bc:all": ("all", "🔥 All (Users + Channels + Groups)")}
        tkey, tlabel = tmap[data]
        await db.set_state(user_id, "bc_compose", {"target": tkey})
        await tg.answer_callback(cq_id)
        await _edit_html(
            chat_id, msg_id,
            f"📢 <b>{tlabel}</b>\n━━━━━━━━━━━━━━━━━━━━━━\n"
            "Ab apna broadcast message bhejo (text, photo, video, caption ya sticker).",
            {"inline_keyboard": [[make_btn("⬅️ ᴛᴀʀɢᴇᴛꜱ", "oc:bc"), make_btn("❌ ᴄᴀɴᴄᴇʟ", "bc:cancel", style="danger")]]},
        )
        return

    if data == "bc:cancel":
        await db.clear_state(user_id)
        await tg.answer_callback(cq_id, "Cancelled.")
        await show_oc_home(chat_id, user_id, msg_id)
        return

    if data == "bc:send":
        if _broadcast_running:
            await tg.answer_callback(cq_id, "Ek broadcast already chal raha hai!", show_alert=True)
            return
        st = await db.get_state(user_id)
        if not st or st.get("action") != "bc_confirm":
            await tg.answer_callback(cq_id, "Session expire ho gaya. Dobara Broadcast dabao.", show_alert=True)
            return
        d = st.get("data") or {}
        await db.clear_state(user_id)
        await tg.answer_callback(cq_id, "Broadcast started!")
        asyncio.create_task(
            _run_broadcast(chat_id, msg_id, int(d["from_chat_id"]), int(d["message_id"]), str(d["target"]))
        )
        return

    if data.startswith("oc:bcfailed:"):
        await tg.answer_callback(cq_id)
        await show_bc_failed(chat_id, int(data.split(":")[2]), msg_id)
        return

    if data == "oc:bccancel":
        global _broadcast_cancel
        _broadcast_cancel = True
        await tg.answer_callback(cq_id, "Stopping broadcast...", show_alert=False)
        return


async def show_delpost_menu(chat_id: int, user_id: int, msg_id: int) -> None:
    _panel_views.pop(user_id, None)
    await prune_dead_live_polls(user_id, force=True)
    polls = await db.list_polls(user_id)
    if not polls:
        await _edit_html(
            chat_id,
            msg_id,
            "✅ <b>ᴀʙʜɪ ᴋᴏɪ ʟɪᴠᴇ ᴘᴏꜱᴛ ʏᴀ ᴅʀᴀꜰᴛ ɴᴀʜɪ ʜᴀɪ.</b>",
            {"inline_keyboard": [[make_btn("⬅️ ʙᴀᴄᴋ", "m:home", style="primary")]]},
        )
        return
    live_n = sum(1 for p in polls if p.get("status") == "live")
    draft_n = max(0, len(polls) - live_n)
    rows: list[list[dict[str, Any]]] = [
        [make_btn(f"🔥 ᴅᴇʟᴇᴛᴇ ᴀʟʟ ({len(polls)})", "dpall:ask", style="danger")]
    ]
    for p in polls[:30]:
        tag = "LIVE" if p.get("status") == "live" else "DRAFT"
        tot = sum(int(c.get("votes", 0)) for c in p.get("candidates", []))
        rows.append([make_btn(f"🗑 {p['title'][:20]} • {tag} ({tot}v)", f"dpask:{p['_id']}", style="danger")])
    rows.append([make_btn("⬅️ ʙᴀᴄᴋ", "m:home", style="primary")])
    extra = f"\n<i>+{len(polls) - 30} aur items (Delete All se sab hatenge).</i>" if len(polls) > 30 else ""
    text = (
        f"🗑 <b>ᴅᴇʟᴇᴛᴇ ᴘᴏꜱᴛꜱ ({len(polls)})</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        f"<blockquote>🟢 ʟɪᴠᴇ : {live_n}  •  📝 ᴅʀᴀꜰᴛ : {draft_n}</blockquote>\n"
        "<i>Ek-ek hatane ke liye post dabao, ya sab clear karne ke liye Delete All dabao.</i>"
        f"{extra}"
    )
    await _edit_html(chat_id, msg_id, text, {"inline_keyboard": rows})


async def handle_callback(cq: dict[str, Any]) -> None:
    cq_id = cq["id"]
    from_user = cq.get("from") or {}
    user_id = int(from_user.get("id", 0))
    data = cq.get("data", "")
    msg = cq.get("message") or {}
    chat_id = int(msg.get("chat", {}).get("id", 0))
    msg_id = int(msg.get("message_id", 0))

    if data.startswith("ended:"):
        await tg.answer_callback(cq_id, "Voting has ended.", show_alert=False)
        return

    if data.startswith("v:"):
        parts = data.split(":")
        if len(parts) != 3 or not parts[2].isdigit():
            await tg.answer_callback(cq_id, "Invalid button.", show_alert=False)
            return
        poll_id, slot = parts[1], int(parts[2])
        poll = await db.get_poll(poll_id)
        if not poll or poll.get("status") != "live":
            await tg.answer_callback(cq_id, "Voting has ended.", show_alert=False)
            return
        cand = next((c for c in poll.get("candidates", []) if int(c["slot"]) == slot), None)
        if not cand:
            await tg.answer_callback(cq_id, "This option is no longer available.", show_alert=False)
            return
        pub_cids = [int(p["chat_id"]) for p in poll.get("published", [])] or [chat_id]
        check_cids = [chat_id] if chat_id in pub_cids else pub_cids
        for check_cid in check_cids:
            member_ok = await _live_is_member(check_cid, user_id)
            if member_ok is False:
                await tg.answer_callback(cq_id, "You have not joined this channel/group yet! Please join first to vote.", show_alert=True)
                return
            if member_ok is None:
                await tg.answer_callback(cq_id, "Could not verify membership. Please try again.", show_alert=True)
                return
        res = await db.cast_vote(poll_id, user_id, slot, False)
        if res == "ok":
            await tg.answer_callback(cq_id, "✅ Verified! Vote submitted successfully.", show_alert=False)
            schedule_refresh(poll_id)
        else:
            await tg.answer_callback(cq_id, "Already voted in this poll!", show_alert=False)
        return

    is_new, _ = await db.upsert_user(user_id, from_user.get("first_name", "User"), from_user.get("username"))
    if is_new:
        asyncio.create_task(notify_user_start(from_user, True, False))

    if data == "fj:check":
        fj_st = await check_bot_fj_status(user_id)
        if fj_st in ("owner", "off", "member", "request"):
            ok_txt = "✅ Request confirmed! Welcome!" if fj_st == "request" else "✅ Verified! Welcome!"
            await tg.answer_callback(cq_id, ok_txt, show_alert=False)
            await send_panel(chat_id, user_id, msg_id)
            return
        await ensure_bot_join(chat_id, user_id, cq_id=cq_id, edit_msg_id=msg_id, status_hint=fj_st)
        return

    if not await ensure_bot_join(chat_id, user_id, cq_id=cq_id, edit_msg_id=msg_id):
        return

    if data.startswith(("oc:", "ofj:", "olg:", "bc:")):
        await handle_owner_callback(cq_id, user_id, chat_id, msg_id, data)
        return

    if data == "m:home":
        await db.clear_state(user_id)
        await tg.answer_callback(cq_id)
        await send_panel(chat_id, user_id, msg_id)
        return

    if data == "m:live":
        await tg.answer_callback(cq_id)
        await show_live(chat_id, user_id, msg_id)
        return

    if data == "m:help":
        _panel_views.pop(user_id, None)
        await tg.answer_callback(cq_id)
        await _edit_html(
            chat_id,
            msg_id,
            render_help_text(),
            {"inline_keyboard": [[make_btn("⬅️ ʙᴀᴄᴋ", "m:home", style="primary")]]},
        )
        return

    if data == "m:new":
        _panel_views.pop(user_id, None)
        await db.set_state(user_id, "new_poll")
        await tg.answer_callback(cq_id)
        await _send_html(chat_id, "Poll ka title bhejo (cancel: /cancel):")
        return

    if data == "m:emoji":
        await db.set_state(user_id, "edit_vote_emoji")
        await tg.answer_callback(cq_id)
        await show_emoji(chat_id, user_id, msg_id)
        return

    if data == "em:rand":
        await db.clear_state(user_id)
        em = random.choice(RANDOM_EMOJIS)
        await db.set_user_cfg(user_id, {"vote_emoji_text": em, "vote_emoji_id": ""})
        await refresh_all_live_polls(user_id)
        await tg.answer_callback(cq_id, f"Set: {em}")
        await show_emoji(chat_id, user_id, msg_id)
        return

    if data == "em:clear":
        await db.clear_state(user_id)
        await db.set_user_cfg(user_id, {"vote_emoji_text": "", "vote_emoji_id": ""})
        await refresh_all_live_polls(user_id)
        await tg.answer_callback(cq_id, "Emoji hata diya.")
        await show_emoji(chat_id, user_id, msg_id)
        return

    if data == "m:chats":
        _panel_views.pop(user_id, None)
        await tg.answer_callback(cq_id)
        chats = await db.list_chats(user_id)
        rows = [[make_btn("➕ ᴀᴅᴅ ᴄʜᴀɴɴᴇʟ / ɢʀᴏᴜᴘ", "c:add", style="success")]]
        for ch in chats[:15]:
            k_icon = "🏘" if ch.get("chat_type") in ("group", "supergroup") else "📢"
            rows.append([make_btn(f"{k_icon} {ch['title'][:22]}", "m:chats"), make_btn("🗑", f"c:del:{ch['chat_id']}", style="danger")])
        rows.append([make_btn("⬅️ ʙᴀᴄᴋ", "m:home")])
        await _edit_html(chat_id, msg_id, "📢 <b>ᴍᴇʀᴇ ᴄʜᴀɴɴᴇʟꜱ & ɢʀᴏᴜᴘꜱ</b>", {"inline_keyboard": rows})
        return

    if data == "c:add":
        _panel_views.pop(user_id, None)
        await db.set_state(user_id, "add_chat")
        await tg.answer_callback(cq_id)
        await _send_html(chat_id, "Bot ko apne Channel ya Group mein Admin banao, phir <code>@username</code>, <code>-100...</code> ID bhejo ya post forward karo.")
        return

    if data.startswith("c:del:"):
        raw_cid = data.split(":")[2]
        if not raw_cid.lstrip("-").isdigit():
            await tg.answer_callback(cq_id, "Invalid chat ID.", show_alert=True)
            return
        await db.delete_chat(user_id, int(raw_cid))
        await tg.answer_callback(cq_id, "Removed.")
        chats = await db.list_chats(user_id)
        rows = [[make_btn("➕ ᴀᴅᴅ ᴄʜᴀɴɴᴇʟ / ɢʀᴏᴜᴘ", "c:add", style="success")]]
        for ch in chats[:15]:
            k_icon = "🏘" if ch.get("chat_type") in ("group", "supergroup") else "📢"
            rows.append([make_btn(f"{k_icon} {ch['title'][:22]}", "m:chats"), make_btn("🗑", f"c:del:{ch['chat_id']}", style="danger")])
        rows.append([make_btn("⬅️ ʙᴀᴄᴋ", "m:home")])
        await _edit_html(chat_id, msg_id, "📢 <b>ᴍᴇʀᴇ ᴄʜᴀɴɴᴇʟꜱ & ɢʀᴏᴜᴘꜱ</b>", {"inline_keyboard": rows})
        return

    if data == "m:stop":
        await tg.answer_callback(cq_id)
        await show_stop_menu(chat_id, user_id, msg_id)
        return

    # --- GROUP STOP HANDLERS START ---
    if data.startswith("stgrp:"):
        try:
            target_cid = int(data.split(":", 1)[1])
        except ValueError:
            await tg.answer_callback(cq_id, "Invalid chat.", show_alert=True)
            return
        await tg.answer_callback(cq_id, "Stopping & picking winner...")
        res = await stop_chat_polls(target_cid, user_id)
        await refresh_owner_views(user_id)
        if not res:
            await show_stop_menu(chat_id, user_id, msg_id)
            return
        note = "" if res["posted"] else "\n<i>Note: Result post bhejne mein error aaya (Post permission check karo).</i>"
        btns: list[list[dict[str, Any]]] = []
        if res.get("winner_url"):
            btns.append([make_btn("👁  ᴠɪᴇᴡ ᴡɪɴɴᴇʀ ᴘᴏꜱᴛ", url=res["winner_url"], style="success")])
        if res.get("result_url"):
            btns.append([make_btn("📋  ᴠɪᴇᴡ ʀᴇꜱᴜʟᴛ ᴘᴏꜱᴛ", url=res["result_url"], style="primary")])
        btns.append([make_btn("⬅️  ᴘᴀɴᴇʟ", "m:home", style="primary")])
        await _edit_html(
            chat_id,
            msg_id,
            f"✅ <b>{res['count']}</b> posts stop ho gaye (<b>{html.escape(res['chat_title'])}</b>)\n"
            f"🏆 <b>ᴡɪɴɴᴇʀ :</b> {html.escape(res['winner'])}{note}",
            {"inline_keyboard": btns},
        )
        return

    if data == "stgrp_all":
        await tg.answer_callback(cq_id, "Stopping all...")
        live_polls = await get_live_polls(user_id)
        seen_chats: set[int] = set()
        for lp in live_polls:
            if len(lp.get("candidates") or []) == 1:
                for pub in (lp.get("published") or []):
                    seen_chats.add(int(pub.get("chat_id", 0)))
        done_lines: list[str] = []
        link_btns: list[list[dict[str, Any]]] = []
        for cid in list(seen_chats):
            res = await stop_chat_polls(cid, user_id)
            if res:
                done_lines.append(f"• {html.escape(res['chat_title'])} ({res['count']}): 🏆 <b>{html.escape(res['winner'])}</b>")
                if res.get("winner_url") and len(link_btns) < 6:
                    link_btns.append([make_btn(f"👁  ᴠɪᴇᴡ ᴡɪɴɴᴇʀ : {res['chat_title'][:16]}", url=res["winner_url"], style="success")])
        for lp in await get_live_polls(user_id):
            info = await stop_single_poll_info(lp["_id"], user_id)
            if info:
                done_lines.append(f"• {html.escape(info['title'])}: <b>{html.escape(info['winner'])}</b>")
                if info.get("winner_url") and len(link_btns) < 6:
                    link_btns.append([make_btn(f"👁  ᴠɪᴇᴡ ᴡɪɴɴᴇʀ : {info['title'][:16]}", url=info["winner_url"], style="success")])
        await refresh_owner_views(user_id)
        link_btns.append([make_btn("⬅️  ᴘᴀɴᴇʟ", "m:home", style="primary")])
        summary = "\n".join(done_lines) if done_lines else "Koi live post nahi mila."
        await _edit_html(
            chat_id,
            msg_id,
            f"✅ <b>ꜱᴀʙ ꜱᴛᴏᴘ ʜᴏ ɢᴀʏᴇ</b>\n━━━━━━━━━━━━━━━━━━━━━━\n{summary}",
            {"inline_keyboard": link_btns},
        )
        return

    if data.startswith("st1:"):
        pid = data.split(":", 1)[1]
        target_p = await db.get_poll(pid, owner_id=user_id)
        if not target_p:
            await tg.answer_callback(cq_id, "Already stopped.", show_alert=True)
            await show_stop_menu(chat_id, user_id, msg_id)
            return
        if len(target_p.get("candidates") or []) == 1:
            t_cids = {int(x.get("chat_id", 0)) for x in (target_p.get("published") or [])}
            live_polls = await get_live_polls(user_id)
            shared_cid = None
            peer_count = 0
            for cid in t_cids:
                peers = [
                    p for p in live_polls
                    if p["_id"] != pid
                    and len(p.get("candidates") or []) == 1
                    and any(int(x.get("chat_id", 0)) == cid for x in (p.get("published") or []))
                ]
                if peers:
                    shared_cid = cid
                    peer_count = len(peers) + 1
                    break
            if shared_cid is not None:
                cmeta = await _chat_meta_map()
                cname = (cmeta.get(shared_cid) or {}).get("title", str(shared_cid))
                await tg.answer_callback(cq_id)
                kb = {
                    "inline_keyboard": [
                        [make_btn(f"🏆 ꜱᴀʙ {peer_count} ꜱᴛᴏᴘ & 1 ᴡɪɴɴᴇʀ", f"stgrp:{shared_cid}", style="success")],
                        [make_btn("⏹ ꜱɪʀꜰ ɪꜱᴇ ꜱᴛᴏᴘ", f"st1ok:{pid}", style="danger")],
                        [make_btn("⬅️ ʙᴀᴄᴋ", "m:stop", style="primary")],
                    ]
                }
                await _edit_html(
                    chat_id,
                    msg_id,
                    f"⚠️ <b>{html.escape(cname)}</b> mein <b>{peer_count}</b> live posts chal rahe hain!\n"
                    "Sabse zyada vote wale ko akela winner banana hai to upar wala button dabao.",
                    kb,
                )
                return
        await tg.answer_callback(cq_id, "Stopping...")
        info = await stop_single_poll_info(pid, user_id)
        await refresh_owner_views(user_id)
        if not info:
            await show_stop_menu(chat_id, user_id, msg_id)
            return
        btns = []
        if info.get("winner_url"):
            btns.append([make_btn("👁  ᴠɪᴇᴡ ᴡɪɴɴᴇʀ ᴘᴏꜱᴛ", url=info["winner_url"], style="success")])
        if info.get("result_url"):
            btns.append([make_btn("📋  ᴠɪᴇᴡ ʀᴇꜱᴜʟᴛ ᴘᴏꜱᴛ", url=info["result_url"], style="primary")])
        btns.append([make_btn("⬅️  ᴘᴀɴᴇʟ", "m:home", style="primary")])
        await _edit_html(
            chat_id,
            msg_id,
            f"✅ <b>{html.escape(info['title'])}</b> stop ho gaya.\n<b>{html.escape(info['winner'])}</b>",
            {"inline_keyboard": btns},
        )
        return

    if data.startswith("st1ok:"):
        pid = data.split(":", 1)[1]
        await tg.answer_callback(cq_id, "Stopping...")
        info = await stop_single_poll_info(pid, user_id)
        await refresh_owner_views(user_id)
        if not info:
            await show_stop_menu(chat_id, user_id, msg_id)
            return
        btns = []
        if info.get("winner_url"):
            btns.append([make_btn("👁  ᴠɪᴇᴡ ᴡɪɴɴᴇʀ ᴘᴏꜱᴛ", url=info["winner_url"], style="success")])
        if info.get("result_url"):
            btns.append([make_btn("📋  ᴠɪᴇᴡ ʀᴇꜱᴜʟᴛ ᴘᴏꜱᴛ", url=info["result_url"], style="primary")])
        btns.append([make_btn("⬅️  ᴘᴀɴᴇʟ", "m:home", style="primary")])
        await _edit_html(
            chat_id,
            msg_id,
            f"✅ <b>{html.escape(info['title'])}</b> stop ho gaya.\n<b>{html.escape(info['winner'])}</b>",
            {"inline_keyboard": btns},
        )
        return
    # --- GROUP STOP HANDLERS END ---

    if data.startswith("stopask:"):
        pid = data.split(":", 1)[1]
        target_p = await db.get_poll(pid, owner_id=user_id)
        if not target_p or target_p.get("status") != "live":
            await tg.answer_callback(cq_id, "Ye poll already band hai ya aapka nahi hai.", show_alert=True)
            return
        await tg.answer_callback(cq_id)
        kb = {"inline_keyboard": [[make_btn("✅ ʜᴀᴀɴ ꜱᴛᴏᴘ", f"stopok:{pid}", style="danger"), make_btn("ᴄᴀɴᴄᴇʟ", "m:stop")]]}
        await _edit_html(chat_id, msg_id, f"<b>{html.escape(target_p['title'])}</b> ki voting stop karein?", kb)
        return

    if data.startswith("stopok:"):
        pid = data.split(":", 1)[1]
        res = await stop_single_poll(pid, user_id)
        if not res:
            await tg.answer_callback(cq_id, "Poll nahi mila.", show_alert=True)
            await send_panel(chat_id, user_id, msg_id)
            return
        wtext, upd, ptitle = res
        await tg.answer_callback(cq_id, "Voting stopped!")
        await refresh_owner_views(user_id)
        asyncio.create_task(send_log(
            "⏹ <b>ᴠᴏᴛɪɴɢ ꜱᴛᴏᴘᴘᴇᴅ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<blockquote>• ʙʏ : {_user_tag(from_user, user_id)}\n"
            f"• ᴛɪᴛʟᴇ : <b>{html.escape(ptitle)}</b>\n"
            f"• ᴡɪɴɴᴇʀ : <b>{html.escape(wtext)}</b>\n"
            f"• ᴛɪᴍᴇ : {fmt_ist(int(time.time()))}</blockquote>"
        ))
        await _edit_html(chat_id, msg_id, f"⏹ <b>ᴠᴏᴛɪɴɢ ꜱᴛᴏᴘᴘᴇᴅ</b>\nᴡɪɴɴᴇʀ: <b>{html.escape(wtext)}</b>\nᴜᴘᴅᴀᴛᴇᴅ: <b>{upd}</b>", {"inline_keyboard": [[make_btn("⬅️ ᴘᴀɴᴇʟ", "m:home", style="primary")]]})
        return

    if data == "stopall:ask":
        live_polls = await get_live_polls(user_id)
        if not live_polls:
            await tg.answer_callback(cq_id, "Koi live poll nahi hai.", show_alert=True)
            return
        await tg.answer_callback(cq_id)
        kb = {"inline_keyboard": [[make_btn(f"🛑 ꜱᴀʙ ({len(live_polls)}) ꜱᴛᴏᴘ", "stopall:ok", style="danger"), make_btn("ᴄᴀɴᴄᴇʟ", "m:stop")]]}
        await _edit_html(chat_id, msg_id, f"Aapke sabhi <b>{len(live_polls)}</b> live polls stop karein?", kb)
        return

    if data == "stopall:ok":
        live_polls = await get_live_polls(user_id)
        stopped = 0
        for p in live_polls:
            if await stop_single_poll(p["_id"], user_id):
                stopped += 1
        await tg.answer_callback(cq_id, f"{stopped} stopped!")
        await refresh_owner_views(user_id)
        asyncio.create_task(send_log(
            "🛑 <b>ᴀʟʟ ᴠᴏᴛɪɴɢ ꜱᴛᴏᴘᴘᴇᴅ</b>\n"
            f"<blockquote>• ʙʏ : {_user_tag(from_user, user_id)}\n"
            f"• ᴄᴏᴜɴᴛ : <b>{stopped}</b>\n"
            f"• ᴛɪᴍᴇ : {fmt_ist(int(time.time()))}</blockquote>"
        ))
        await _edit_html(chat_id, msg_id, f"🛑 <b>{stopped}</b> live poll(s) stop ho gaye!", {"inline_keyboard": [[make_btn("⬅️ ᴘᴀɴᴇʟ", "m:home", style="primary")]]})
        return

    if data == "m:delpost":
        await tg.answer_callback(cq_id)
        await show_delpost_menu(chat_id, user_id, msg_id)
        return

    if data == "dpall:ask":
        polls = await db.list_polls(user_id)
        if not polls:
            await tg.answer_callback(cq_id, "Koi post nahi hai.", show_alert=True)
            await show_delpost_menu(chat_id, user_id, msg_id)
            return
        await tg.answer_callback(cq_id)
        kb = {
            "inline_keyboard": [
                [
                    make_btn(f"✅ ʜᴀᴀɴ ꜱᴀʙ ({len(polls)}) ᴅᴇʟᴇᴛᴇ", "dpall:ok", style="danger"),
                    make_btn("ᴄᴀɴᴄᴇʟ", "m:delpost", style="primary"),
                ]
            ]
        }
        await _edit_html(
            chat_id,
            msg_id,
            f"⚠️ <b>ꜱᴀʙ ({len(polls)}) ᴘᴏꜱᴛ / ᴅʀᴀꜰᴛ ᴄʟᴇᴀʀ ᴋᴀʀᴇɪɴ?</b>",
            kb,
        )
        return

    if data == "dpall:ok":
        await tg.answer_callback(cq_id, "Deleting all...")
        deleted_polls = await db.delete_all_polls(user_id)
        del_total = 0
        del_ok = 0
        for dp in deleted_polls:
            for pub in dp.get("published", []):
                del_total += 1
                res = await _delete_msg(pub["chat_id"], pub["message_id"])
                if res.get("ok") or "not found" in str(res.get("description", "")).lower():
                    del_ok += 1
        await refresh_owner_views(user_id)
        if deleted_polls:
            asyncio.create_task(send_log(
                "🗑 <b>ᴀʟʟ ᴘᴏꜱᴛꜱ ᴄʟᴇᴀʀᴇᴅ</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                f"<blockquote>• ʙʏ : {_user_tag(from_user, user_id)}\n"
                f"• ᴄᴏᴜɴᴛ : <b>{len(deleted_polls)}</b>\n"
                f"• ᴄʜᴀᴛ ᴘᴏꜱᴛꜱ : {del_ok}/{del_total}\n"
                f"• ᴛɪᴍᴇ : {fmt_ist(int(time.time()))}</blockquote>"
            ))
        post_line = f"\nChat posts cleared: <b>{del_ok}/{del_total}</b>" if del_total else ""
        note = "\n<i>Kuch Telegram posts permission ki wajah se delete nahi hue.</i>" if del_total > del_ok else ""
        await _edit_html(
            chat_id,
            msg_id,
            f"✅ <b>{len(deleted_polls)}</b> item(s) completely clear ho gaye.{post_line}{note}",
            {"inline_keyboard": [[make_btn("⬅️ ᴘᴀɴᴇʟ", "m:home", style="primary")]]},
        )
        return

    if data.startswith("dpask:"):
        pid = data.split(":", 1)[1]
        target_p = await db.get_poll(pid, owner_id=user_id)
        if not target_p:
            await tg.answer_callback(cq_id, "Already deleted.", show_alert=True)
            await show_delpost_menu(chat_id, user_id, msg_id)
            return
        await tg.answer_callback(cq_id)
        st_lbl = "🟢 LIVE" if target_p.get("status") == "live" else "📝 DRAFT"
        tot_v = sum(int(c.get("votes", 0)) for c in target_p.get("candidates", []))
        pub_n = len(target_p.get("published", []))
        kb = {
            "inline_keyboard": [
                [
                    make_btn("✅ ʜᴀᴀɴ ᴅᴇʟᴇᴛᴇ", f"dpok:{pid}", style="danger"),
                    make_btn("ᴄᴀɴᴄᴇʟ", "m:delpost", style="primary"),
                ]
            ]
        }
        await _edit_html(
            chat_id,
            msg_id,
            f"🗑 <b>{html.escape(target_p['title'])}</b> delete karein?\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<blockquote>• ꜱᴛᴀᴛᴜꜱ : <b>{st_lbl}</b>  •  ɪᴅ : <code>{pid}</code>\n"
            f"• ᴠᴏᴛᴇꜱ : {tot_v}  •  ᴘᴏꜱᴛᴇᴅ : {pub_n}</blockquote>",
            kb,
        )
        return

    if data.startswith("dpok:"):
        pid = data.split(":", 1)[1]
        target_p = await db.get_poll(pid, owner_id=user_id)
        if not target_p:
            await tg.answer_callback(cq_id, "Already deleted.", show_alert=True)
            await show_delpost_menu(chat_id, user_id, msg_id)
            return
        await tg.answer_callback(cq_id, "Deleting...")
        pub_list = list(target_p.get("published") or [])
        await db.delete_poll(pid, user_id)
        del_ok = 0
        for pub in pub_list:
            res = await _delete_msg(pub["chat_id"], pub["message_id"])
            if res.get("ok") or "not found" in str(res.get("description", "")).lower():
                del_ok += 1
        await refresh_owner_views(user_id)
        asyncio.create_task(send_log(
            "🗑 <b>ɢɪᴠᴇᴀᴡᴀʏ ᴅᴇʟᴇᴛᴇᴅ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<blockquote>• ʙʏ : {_user_tag(from_user, user_id)}\n"
            f"• ᴛɪᴛʟᴇ : <b>{html.escape(target_p['title'])}</b>\n"
            f"• ᴘᴏꜱᴛꜱ ᴄʟᴇᴀʀᴇᴅ : {del_ok}/{len(pub_list)}\n"
            f"• ᴛɪᴍᴇ : {fmt_ist(int(time.time()))}</blockquote>"
        ))
        rem = len(await db.list_polls(user_id))
        btns: list[list[dict[str, Any]]] = []
        if rem > 0:
            btns.append([make_btn(f"🗑 ᴀᴜʀ ᴅᴇʟᴇᴛᴇ ({rem})", "m:delpost", style="danger")])
        btns.append([make_btn("⬅️ ᴘᴀɴᴇʟ", "m:home", style="primary")])
        post_line = f"\nChat post cleared: <b>{del_ok}/{len(pub_list)}</b>" if pub_list else ""
        note = "\n<i>Note: Channel post permission ki wajah se delete nahi hua.</i>" if len(pub_list) > del_ok else ""
        await _edit_html(
            chat_id,
            msg_id,
            f"✅ <b>{html.escape(target_p['title'])}</b> delete ho gaya.{post_line}{note}",
            {"inline_keyboard": btns},
        )
        return

    poll = await db.get_active_poll(user_id)
    if not poll:
        await tg.answer_callback(cq_id, "Pehle Add New Poll dabao!", show_alert=True)
        return

    if data == "m:addc":
        await db.set_state(user_id, "add_candidates")
        await tg.answer_callback(cq_id)
        await show_candidates(chat_id, user_id, poll, msg_id)
        return

    if data == "btn:default":
        await db.clear_state(user_id)
        await db.upsert_candidate(poll["_id"], 1, "Vote", owner_id=user_id)
        if poll.get("status") == "live":
            schedule_refresh(poll["_id"])
        await tg.answer_callback(cq_id, 'Default "Vote" button set!', show_alert=False)
        fresh = await db.get_poll(poll["_id"], owner_id=user_id)
        await show_candidates(chat_id, user_id, fresh or poll, msg_id)
        return

    if data.startswith("rm:"):
        await db.remove_candidate(poll["_id"], int(data.split(":")[1]), owner_id=user_id)
        await tg.answer_callback(cq_id, "Removed.")
        if poll.get("status") == "live":
            schedule_refresh(poll["_id"])
        fresh = await db.get_poll(poll["_id"], owner_id=user_id)
        await show_candidates(chat_id, user_id, fresh or poll, msg_id)
        return

    if data == "m:send":
        _panel_views.pop(user_id, None)
        await tg.answer_callback(cq_id)
        chats = await db.list_chats(user_id)
        if not chats:
            await _edit_html(chat_id, msg_id, "Pehle <b>Add Channel / Group</b> se apna channel ya group add karo.", {"inline_keyboard": [[make_btn("⬅️ ʙᴀᴄᴋ", "m:home")]]})
            return
        rows = []
        for c in chats[:15]:
            k_icon = "🏘" if c.get("chat_type") in ("group", "supergroup") else "📢"
            rows.append([make_btn(f"{k_icon} {c['title'][:28]}", f"send:{c['chat_id']}", style="success")])
        rows.append([make_btn("⬅️ ʙᴀᴄᴋ", "m:home")])
        auto_note = "" if poll.get("candidates") else "\n<i>(Auto button: Vote • 0)</i>"
        await _edit_html(chat_id, msg_id, f"<b>ᴄʜᴀɴɴᴇʟ / ɢʀᴏᴜᴘ ꜱᴇʟᴇᴄᴛ ᴋᴀʀᴏ :</b>{auto_note}", {"inline_keyboard": rows})
        return

    if data.startswith("send:"):
        target_cid = int(data.split(":")[1])
        ch_info = await db.get_chat(user_id, target_cid)
        if not ch_info:
            await tg.answer_callback(cq_id, "Ye chat aapke account mein saved nahi hai.", show_alert=True)
            return
        await tg.answer_callback(cq_id, "Sending...")
        if not poll.get("candidates"):
            await db.upsert_candidate(poll["_id"], 1, "Vote", owner_id=user_id)
            poll = await db.get_poll(poll["_id"], owner_id=user_id) or poll
        ucfg = await db.get_user_cfg(user_id)
        live_poll = dict(poll)
        live_poll["status"] = "live"
        text = render_poll_text(live_poll)
        kb = render_poll_keyboard(
            live_poll,
            vote_emoji_id=str(ucfg.get("vote_emoji_id") or ""),
            vote_emoji_text=str(ucfg.get("vote_emoji_text") or ""),
        )
        res = await _send_html(target_cid, text, kb)
        if not res.get("ok"):
            await _send_html(chat_id, f"❌ Fail: <code>{html.escape(str(res.get('description', 'Error')))}</code>")
            return
        sent_msg_id = int(res["result"]["message_id"])
        await db.add_published(poll["_id"], target_cid, sent_msg_id, False, owner_id=user_id)
        await refresh_owner_views(user_id)
        link = _build_post_link(ch_info, target_cid, sent_msg_id)
        c_ref = f"@{ch_info['username']}" if ch_info.get("username") else str(target_cid)
        k_label = "ɢʀᴏᴜᴘ" if ch_info.get("chat_type") in ("group", "supergroup") else "ᴄʜᴀɴɴᴇʟ"
        c_names = ", ".join(c["name"] for c in sorted(poll.get("candidates", []), key=lambda x: x["slot"])[:6])
        log_kb = {"inline_keyboard": [[make_btn("🔗 ᴠɪᴇᴡ ᴘᴏꜱᴛ", url=link, style="primary")]]} if link else None
        asyncio.create_task(send_log(
            "🚀 <b>ɢɪᴠᴇᴀᴡᴀʏ ᴘᴏꜱᴛᴇᴅ ʟɪᴠᴇ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<blockquote>• ʙʏ : {_user_tag(from_user, user_id)}\n"
            f"• ᴛɪᴛʟᴇ : <b>{html.escape(poll['title'])}</b>\n"
            f"• ʙᴜᴛᴛᴏɴ : {html.escape(c_names[:140])}\n"
            f"• {k_label} : <b>{html.escape(ch_info['title'])}</b> (<code>{html.escape(c_ref)}</code>)\n"
            f"• ᴛɪᴍᴇ : {fmt_ist(int(time.time()))}</blockquote>",
            log_kb,
        ))
        kb_done = {"inline_keyboard": ([[make_btn("🔗 ᴘᴏꜱᴛ ᴅᴇᴋʜᴏ", url=link, style="primary")]] if link else []) + [[make_btn("⬅️ ᴘᴀɴᴇʟ", "m:home")]]}
        await _edit_html(chat_id, msg_id, "✅ <b>ᴘᴏꜱᴛ ʟɪᴠᴇ ʜᴏ ɢᴀʏᴀ!</b>", kb_done)
        return


async def handle_chat_member(upd: dict[str, Any]) -> None:
    chat = upd.get("chat") or {}
    chat_id = int(chat.get("id", 0))
    old_member = upd.get("old_chat_member") or {}
    new_member = upd.get("new_chat_member") or {}
    old_st = old_member.get("status", "")
    new_st = new_member.get("status", "")
    member_user = new_member.get("user") or {}
    user_id = int(member_user.get("id", 0))
    if not chat_id or not user_id:
        return
    was_in = old_st in ("member", "administrator", "creator") or (old_st == "restricted" and bool(old_member.get("is_member", False)))
    is_in = new_st in ("member", "administrator", "creator") or (new_st == "restricted" and bool(new_member.get("is_member", False)))
    is_out = new_st in ("left", "kicked") or (new_st == "restricted" and not bool(new_member.get("is_member", False)))

    if is_in or is_out:
        await db.delete_join_request(chat_id, user_id)

    if was_in and is_out:
        for pid in await db.remove_user_votes_for_chat(chat_id, user_id):
            schedule_refresh(pid)
        gcfg = await db.get_global()
        fj_cid = gcfg.get("bot_fj_chat_id")
        if fj_cid and int(fj_cid) == chat_id and not is_owner(user_id):
            _panel_views.pop(user_id, None)
            if await db.get_user(user_id):
                title = chat.get("title") or chat.get("username") or str(chat_id)
                asyncio.create_task(send_log(
                    "🚪 <b>ᴜꜱᴇʀ ʟᴇꜰᴛ ꜰᴏʀᴄᴇ ᴊᴏɪɴ</b>\n"
                    "━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"<blockquote>• ᴜꜱᴇʀ : {_user_tag(member_user, user_id)}\n"
                    f"• ᴄʜᴀᴛ : <b>{html.escape(title)}</b>\n"
                    f"• ᴛɪᴍᴇ : {fmt_ist(int(time.time()))}</blockquote>"
                ))


async def handle_my_chat_member(upd: dict[str, Any]) -> None:
    chat = upd.get("chat") or {}
    chat_id = int(chat.get("id", 0))
    ctype = chat.get("type", "")
    old_member = upd.get("old_chat_member") or {}
    new_member = upd.get("new_chat_member") or {}
    old_st = old_member.get("status", "")
    new_st = new_member.get("status", "")
    actor = upd.get("from") or {}
    actor_id = int(actor.get("id", 0))
    if not chat_id:
        return

    if ctype == "private":
        blocked = new_st == "kicked"
        await db.set_user_blocked(chat_id, blocked)
        if old_st != new_st:
            badge = "🚫 <b>ᴜꜱᴇʀ ʙʟᴏᴄᴋᴇᴅ ʙᴏᴛ</b>" if blocked else "✅ <b>ᴜꜱᴇʀ ᴜɴʙʟᴏᴄᴋᴇᴅ ʙᴏᴛ</b>"
            await send_log(f"{badge}\n<blockquote>• ᴜꜱᴇʀ : {_user_tag(actor, chat_id)}\n• ᴛɪᴍᴇ : {fmt_ist(int(time.time()))}</blockquote>")
        return

    title = chat.get("title") or chat.get("username") or str(chat_id)
    uname = chat.get("username")
    c_ref = f"@{uname}" if uname else str(chat_id)
    is_grp = ctype in ("group", "supergroup")
    can_post = True if is_grp else (new_st == "creator" or bool(new_member.get("can_post_messages", False)))
    can_edit = True if is_grp else (new_st == "creator" or bool(new_member.get("can_edit_messages", False)))
    can_del = (new_st == "creator" or bool(new_member.get("can_delete_messages", False)))

    await db.upsert_bot_chat(
        chat_id, title, uname, ctype, actor_id or None, new_st, can_post,
        actor.get("first_name", ""), actor.get("username"),
    )

    if new_st in ("left", "kicked"):
        await db.remove_published_chat(chat_id)

    was_admin = old_st in ("administrator", "creator")
    is_admin_now = new_st in ("administrator", "creator")
    now_str = fmt_ist(int(time.time()))
    k_label = "ɢʀᴏᴜᴘ" if is_grp else "ᴄʜᴀɴɴᴇʟ"

    if is_admin_now and not was_admin:
        perms = f"Post: {'✅' if can_post else '❌'} | Edit: {'✅' if can_edit else '❌'} | Del: {'✅' if can_del else '❌'}"
        text = (
            f"🎉 <b>ʙᴏᴛ ᴍᴀᴅᴇ ᴀᴅᴍɪɴ ({k_label})</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<blockquote>• ᴄʜᴀᴛ : <b>{html.escape(title)}</b>\n"
            f"• ɪᴅ / ᴜꜱᴇʀ : <code>{html.escape(c_ref)}</code> ({html.escape(ctype)})\n"
            f"• ᴀᴅᴅᴇᴅ ʙʏ : {_user_tag(actor, actor_id)}\n"
            f"• ᴘᴇʀᴍꜱ : {perms}\n"
            f"• ᴛɪᴍᴇ : {now_str}</blockquote>"
        )
        await send_log(text)
    elif (was_admin and not is_admin_now) or (new_st in ("left", "kicked") and old_st not in ("left", "kicked")):
        label = f"🗑 <b>ʙᴏᴛ ʀᴇᴍᴏᴠᴇᴅ ({k_label})</b>" if new_st in ("left", "kicked") else f"⚠️ <b>ʙᴏᴛ ᴅᴇᴍᴏᴛᴇᴅ ({k_label})</b>"
        text = (
            f"{label}\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<blockquote>• ᴄʜᴀᴛ : <b>{html.escape(title)}</b>\n"
            f"• ɪᴅ / ᴜꜱᴇʀ : <code>{html.escape(c_ref)}</code>\n"
            f"• ʙʏ : {_user_tag(actor, actor_id)}\n"
            f"• ꜱᴛᴀᴛᴜꜱ : {html.escape(old_st)} → {html.escape(new_st)}\n"
            f"• ᴛɪᴍᴇ : {now_str}</blockquote>"
        )
        await send_log(text)


async def handle_chat_join_request(upd: dict[str, Any]) -> None:
    chat = upd.get("chat") or {}
    chat_id = int(chat.get("id", 0))
    from_user = upd.get("from") or {}
    user_id = int(from_user.get("id", 0))
    if not chat_id or not user_id:
        return
    inv = upd.get("invite_link") or {}
    await db.save_join_request(chat_id, user_id, str(inv.get("invite_link") or ""))
    gcfg = await db.get_global()
    fj_cid = gcfg.get("bot_fj_chat_id")
    if fj_cid and int(fj_cid) == chat_id and bool(gcfg.get("bot_fj_enabled", False)):
        title = chat.get("title") or chat.get("username") or str(chat_id)
        asyncio.create_task(send_log(
            "📩 <b>ꜰᴏʀᴄᴇ ᴊᴏɪɴ ʀᴇǫᴜᴇꜱᴛ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<blockquote>• ᴜꜱᴇʀ : {_user_tag(from_user, user_id)}\n"
            f"• ᴄʜᴀᴛ : <b>{html.escape(title)}</b>\n"
            f"• ᴛɪᴍᴇ : {fmt_ist(int(time.time()))}</blockquote>"
        ))


async def process_update(upd: dict[str, Any]) -> None:
    try:
        if "callback_query" in upd:
            await handle_callback(upd["callback_query"])
        elif "message" in upd:
            await handle_message(upd["message"])
        elif "chat_member" in upd:
            await handle_chat_member(upd["chat_member"])
        elif "my_chat_member" in upd:
            await handle_my_chat_member(upd["my_chat_member"])
        elif "chat_join_request" in upd:
            await handle_chat_join_request(upd["chat_join_request"])
    except Exception:
        log.exception("Update error")


async def _auto_prune_loop() -> None:
    while True:
        await asyncio.sleep(60)
        try:
            await prune_dead_live_polls(None, force=True)
        except Exception:
            log.exception("auto_prune error")


async def main() -> None:
    global BOT_ID, BOT_USERNAME
    await db.init(OWNER_ID)
    await tg.start()
    prune_task: asyncio.Task | None = None
    try:
        me = await tg.get_me()
        if not me:
            raise RuntimeError("Invalid BOT_TOKEN")
        BOT_ID = int(me["id"])
        BOT_USERNAME = me.get("username", "")
        log.info("Started as @%s (%s)", BOT_USERNAME, BOT_ID)

        prune_task = asyncio.create_task(_auto_prune_loop())
        offset = 0
        while True:
            updates = await _get_updates(offset=offset, timeout=30)
            for upd in updates:
                offset = int(upd["update_id"]) + 1
                asyncio.create_task(process_update(upd))
            if not updates:
                await asyncio.sleep(0.5)
    finally:
        if prune_task:
            prune_task.cancel()
        for task in list(_refresh_tasks.values()):
            task.cancel()
        await tg.close()


if __name__ == "__main__":
    asyncio.run(main())
