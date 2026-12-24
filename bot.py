import asyncio
import html
import json
import logging
import random
import re
import urllib.error
import urllib.request
from typing import Any

from config import BOT_TOKEN, MONGO_DB_NAME, MONGO_URI, OWNER_ID
from db import Database
from tg import TelegramAPI
from ui import (
    TAGLINES,
    compute_winners,
    fmt_ist,
    make_btn,
    render_fj_prompt,
    render_live_text,
    render_oc_home_keyboard,
    render_oc_home_text,
    render_oc_stats_text,
    render_owner_keyboard,
    render_owner_text,
    render_poll_keyboard,
    render_poll_text,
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
_refresh_tasks: dict[str, asyncio.Task] = {}
_panel_views: dict[int, tuple[str, int, int]] = {}
_broadcast_running = False
_broadcast_cancel = False


def is_owner(user_id: int) -> bool:
    return int(user_id) == int(OWNER_ID)


def _copy_message_sync(chat_id: int, from_chat_id: int, message_id: int) -> dict[str, Any]:
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/copyMessage"
    payload = json.dumps({
        "chat_id": int(chat_id),
        "from_chat_id": int(from_chat_id),
        "message_id": int(message_id),
    }).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            return json.loads(raw)
        except Exception:
            return {"ok": False, "error_code": e.code, "description": raw[:200]}
    except Exception as e:
        return {"ok": False, "error_code": 0, "description": str(e)[:200]}


async def tg_copy_message(chat_id: int, from_chat_id: int, message_id: int) -> dict[str, Any]:
    return await asyncio.to_thread(_copy_message_sync, chat_id, from_chat_id, message_id)


async def get_live_polls(owner_id: int) -> list[dict[str, Any]]:
    polls = await db.list_polls(owner_id)
    return [p for p in polls if p.get("status") == "live"]


async def ensure_bot_join(
    chat_id: int,
    user_id: int,
    cq_id: str | None = None,
    edit_msg_id: int | None = None,
) -> bool:
    if is_owner(user_id):
        return True
    gcfg = await db.get_global()
    fj_on = bool(gcfg.get("bot_fj_enabled", False))
    fj_cid = gcfg.get("bot_fj_chat_id")
    if not fj_on or not fj_cid:
        return True

    member_ok = await tg.is_member(int(fj_cid), user_id)
    if member_ok is True:
        return True

    fj_title = gcfg.get("bot_fj_title") or "Official Channel"
    fj_user = gcfg.get("bot_fj_username") or ""
    fj_link = gcfg.get("bot_fj_link") or (f"https://t.me/{fj_user}" if fj_user else "")
    extra = ""
    if member_ok is None:
        extra = "Abhi membership verify nahi ho payi. Thodi der baad Verify dabao."
        alert_txt = "Membership verify nahi ho paya. Thodi der baad try karo."
    else:
        alert_txt = "Pehle channel join karo, phir Verify dabao!"

    text, kb = render_fj_prompt(fj_title, fj_link, extra)
    if cq_id:
        await tg.answer_callback(cq_id, alert_txt, show_alert=True)
    if edit_msg_id:
        res = await tg.edit_message_text(chat_id, edit_msg_id, text, kb)
        if res.get("ok"):
            return False
    await tg.send_message(chat_id, text, kb)
    return False


async def send_panel(chat_id: int, user_id: int, edit_msg_id: int | None = None) -> None:
    poll = await db.get_active_poll(user_id)
    live_polls = await get_live_polls(user_id)
    text = render_owner_text(poll, live_polls)
    kb = render_owner_keyboard(is_owner_user=is_owner(user_id))
    if edit_msg_id:
        res = await tg.edit_message_text(chat_id, edit_msg_id, text, kb)
        if res.get("ok"):
            _panel_views[user_id] = ("home", chat_id, edit_msg_id)
            return
    sent = await tg.send_message(chat_id, text, kb)
    mid = (sent.get("result") or {}).get("message_id")
    if mid:
        _panel_views[user_id] = ("home", chat_id, int(mid))


async def show_live(chat_id: int, user_id: int, edit_msg_id: int | None = None) -> None:
    live_polls = await get_live_polls(user_id)
    text = render_live_text(live_polls)
    kb = {
        "inline_keyboard": [
            [make_btn("🔄 Refresh", "m:live", style="primary"), make_btn("⏹ Stop Vote", "m:stop", style="danger")],
            [make_btn("⬅️ Back", "m:home", style="primary")],
        ]
    }
    if edit_msg_id:
        res = await tg.edit_message_text(chat_id, edit_msg_id, text, kb)
        if res.get("ok"):
            _panel_views[user_id] = ("live", chat_id, edit_msg_id)
            return
    sent = await tg.send_message(chat_id, text, kb)
    mid = (sent.get("result") or {}).get("message_id")
    if mid:
        _panel_views[user_id] = ("live", chat_id, int(mid))


async def show_emoji(chat_id: int, user_id: int, edit_msg_id: int | None = None) -> None:
    _panel_views.pop(user_id, None)
    ucfg = await db.get_user_cfg(user_id)
    etext = ucfg.get("vote_emoji_text") or ""
    eid = ucfg.get("vote_emoji_id") or ""
    cur = etext if etext else (f"Custom ID: {eid}" if eid else "None")
    text = (
        f"<b>😀 Button Emoji</b>\n"
        f"Current: <b>{html.escape(cur)}</b>\n\n"
        "Koi bhi normal emoji bhejo (jaise 🔥, ❤️, 👍) ya neeche <b>Random</b> dabao."
    )
    kb = {
        "inline_keyboard": [
            [make_btn("🎲 Random", "em:rand", style="success"), make_btn("❌ Hatao", "em:clear", style="danger")],
            [make_btn("⬅️ Back", "m:home", style="primary")],
        ]
    }
    if edit_msg_id:
        res = await tg.edit_message_text(chat_id, edit_msg_id, text, kb)
        if res.get("ok"):
            return
    await tg.send_message(chat_id, text, kb)


async def show_candidates(chat_id: int, user_id: int, poll: dict[str, Any], edit_msg_id: int | None = None) -> None:
    _panel_views.pop(user_id, None)
    cands = sorted(poll.get("candidates", []), key=lambda x: x["slot"])
    rows = [[make_btn(f"{c['name']} • {c.get('votes', 0)}", "m:addc"), make_btn("🗑", f"rm:{c['slot']}", style="danger")] for c in cands]
    rows.append([make_btn("⬅️ Back", "m:home", style="primary")])
    text = (
        f"<b>👤 Add Naam — {html.escape(poll['title'])}</b>\n"
        "Seedha naam bhejo (1 line = 1 naam), jaise:\n"
        "<code>Sarkar\nRahul</code>"
    )
    kb = {"inline_keyboard": rows}
    if edit_msg_id:
        res = await tg.edit_message_text(chat_id, edit_msg_id, text, kb)
        if res.get("ok"):
            return
    await tg.send_message(chat_id, text, kb)


async def show_oc_home(chat_id: int, user_id: int, edit_msg_id: int | None = None) -> None:
    _panel_views.pop(user_id, None)
    gcfg = await db.get_global()
    stats = await db.get_global_stats()
    fj_active = bool(gcfg.get("bot_fj_enabled", False) and gcfg.get("bot_fj_chat_id"))
    text = render_oc_home_text(gcfg, stats)
    kb = render_oc_home_keyboard(fj_active)
    if edit_msg_id:
        res = await tg.edit_message_text(chat_id, edit_msg_id, text, kb)
        if res.get("ok"):
            return
    await tg.send_message(chat_id, text, kb)


async def show_oc_stats(chat_id: int, edit_msg_id: int | None = None) -> None:
    stats = await db.get_global_stats()
    text = render_oc_stats_text(stats)
    kb = {
        "inline_keyboard": [
            [
                make_btn(f"👥 Users List ({stats['total_users']})", "oc:users:0", style="primary"),
                make_btn(f"📢 Channels ({stats['total_channels']})", "oc:chans:0", style="primary"),
            ],
            [make_btn("🔄 Refresh", "oc:stats", style="success")],
            [make_btn("⬅️ Owner Control", "oc:home", style="primary")],
        ]
    }
    if edit_msg_id:
        res = await tg.edit_message_text(chat_id, edit_msg_id, text, kb)
        if res.get("ok"):
            return
    await tg.send_message(chat_id, text, kb)


async def show_oc_users(chat_id: int, page: int, edit_msg_id: int) -> None:
    items = await db.get_user_summaries()
    per_page = 8
    max_page = max(0, (len(items) - 1) // per_page) if items else 0
    page = max(0, min(page, max_page))
    chunk = items[page * per_page : (page + 1) * per_page]

    lines = [
        f"👥 <b>All Users ({len(items)})</b> — Page {page + 1}/{max_page + 1}",
        "━━━━━━━━━━━━━━━━━━━━━━",
    ]
    rows: list[list[dict[str, Any]]] = []
    if not chunk:
        lines.append("Abhi koi user nahi hai.")
    for u in chunk:
        uname = f"@{u['username']}" if u.get("username") else str(u["user_id"])
        label = f"{u['first_name'][:16]} ({uname[:12]}) • Ch:{u['channels']} P:{u['polls']}"
        rows.append([make_btn(label[:58], f"oc:u:{u['user_id']}:0", style="primary")])

    nav: list[dict[str, Any]] = []
    if page > 0:
        nav.append(make_btn("⬅️ Prev", f"oc:users:{page - 1}"))
    if page < max_page:
        nav.append(make_btn("Next ➡️", f"oc:users:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([make_btn("⬅️ Stats", "oc:stats", style="primary")])
    await tg.edit_message_text(chat_id, edit_msg_id, "\n".join(lines), {"inline_keyboard": rows})


async def show_oc_user_detail(chat_id: int, target_uid: int, page: int, edit_msg_id: int) -> None:
    u = await db.get_user(target_uid)
    chats = await db.get_user_all_chats(target_uid)
    polls = await db.list_polls(target_uid)

    name = html.escape((u or {}).get("first_name") or f"User {target_uid}")
    uname = f"@{(u or {}).get('username')}" if (u or {}).get("username") else "None"
    joined = fmt_ist((u or {}).get("joined_at", 0))
    blocked = "Yes" if (u or {}).get("blocked") else "No"

    lines = [
        f"👤 <b>{name}</b>",
        "━━━━━━━━━━━━━━━━━━━━━━",
        f"• ID: <code>{target_uid}</code>  •  Username: {html.escape(uname)}",
        f"• Joined: {joined}  •  Blocked: {blocked}",
        f"• Channels: <b>{len(chats)}</b>  •  Polls: <b>{len(polls)}</b>",
    ]
    if chats:
        lines.append("\n<b>📢 Channels:</b>")
        for ch in chats[:10]:
            c_uname = f"@{ch['username']}" if ch.get("username") else str(ch["chat_id"])
            lines.append(f"  • {html.escape(ch['title'][:28])} — <code>{html.escape(c_uname)}</code>")
        if len(chats) > 10:
            lines.append(f"  <i>+{len(chats) - 10} aur channels</i>")

    per_page = 6
    max_page = max(0, (len(polls) - 1) // per_page) if polls else 0
    page = max(0, min(page, max_page))
    p_chunk = polls[page * per_page : (page + 1) * per_page]

    rows: list[list[dict[str, Any]]] = []
    if p_chunk:
        lines.append(f"\n<b>🗳 Giveaways / Polls (Page {page + 1}/{max_page + 1}):</b>")
    for p in p_chunk:
        st = p.get("status", "draft")
        icon = "🟢" if st == "live" else ("⏹" if st == "ended" else "📝")
        tot = sum(int(c.get("votes", 0)) for c in p.get("candidates", []))
        rows.append([make_btn(f"{icon} {p['title'][:28]} ({tot} votes)", f"oc:p:{p['_id']}", style="primary")])

    nav: list[dict[str, Any]] = []
    if page > 0:
        nav.append(make_btn("⬅️ Prev", f"oc:u:{target_uid}:{page - 1}"))
    if page < max_page:
        nav.append(make_btn("Next ➡️", f"oc:u:{target_uid}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([make_btn("⬅️ Users List", "oc:users:0", style="primary")])
    text = "\n".join(lines)
    await tg.edit_message_text(chat_id, edit_msg_id, text[:3950], {"inline_keyboard": rows})


async def show_oc_channels(chat_id: int, page: int, edit_msg_id: int) -> None:
    recs = await db.get_all_channel_records()
    per_page = 10
    max_page = max(0, (len(recs) - 1) // per_page) if recs else 0
    page = max(0, min(page, max_page))
    chunk = recs[page * per_page : (page + 1) * per_page]

    lines = [
        f"📢 <b>All Channels ({len(recs)})</b> — Page {page + 1}/{max_page + 1}",
        "━━━━━━━━━━━━━━━━━━━━━━",
    ]
    if not chunk:
        lines.append("Abhi koi active channel nahi mila.")
    for r in chunk:
        ref = f"@{r['username']}" if r.get("username") else f"<code>{r['chat_id']}</code>"
        owners_txt = ", ".join(str(x) for x in r["owners"][:2]) if r["owners"] else "unknown"
        lines.append(
            f"• <b>{html.escape(r['title'][:28])}</b> ({ref})\n"
            f"  └ Type: {html.escape(r['chat_type'])} • By: <code>{html.escape(owners_txt)}</code>"
        )

    rows: list[list[dict[str, Any]]] = []
    nav: list[dict[str, Any]] = []
    if page > 0:
        nav.append(make_btn("⬅️ Prev", f"oc:chans:{page - 1}"))
    if page < max_page:
        nav.append(make_btn("Next ➡️", f"oc:chans:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([make_btn("⬅️ Stats", "oc:stats", style="primary")])
    await tg.edit_message_text(chat_id, edit_msg_id, "\n".join(lines)[:3950], {"inline_keyboard": rows})


async def refresh_poll_posts(poll_id: str) -> int:
    poll = await db.get_poll(poll_id)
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
    updated = 0
    for pub in poll.get("published", []):
        cid = pub["chat_id"]
        mid = pub["message_id"]
        if pub.get("has_photo"):
            res = await tg.edit_message_caption(cid, mid, text, kb)
        else:
            res = await tg.edit_message_text(cid, mid, text, kb)
        if res.get("ok"):
            updated += 1
        elif res.get("error_code") == 429:
            wait = float(res.get("parameters", {}).get("retry_after", 2))
            await asyncio.sleep(wait + 0.5)
            if pub.get("has_photo"):
                res2 = await tg.edit_message_caption(cid, mid, text, kb)
            else:
                res2 = await tg.edit_message_text(cid, mid, text, kb)
            if res2.get("ok"):
                updated += 1
    return updated


async def refresh_owner_views(owner_uid: int) -> None:
    view = _panel_views.get(owner_uid)
    if not view:
        return
    mode, cid, mid = view
    poll = await db.get_active_poll(owner_uid)
    live_polls = await get_live_polls(owner_uid)
    if mode == "home":
        text = render_owner_text(poll, live_polls)
        kb = render_owner_keyboard(is_owner_user=is_owner(owner_uid))
    else:
        text = render_live_text(live_polls)
        kb = {
            "inline_keyboard": [
                [make_btn("🔄 Refresh", "m:live", style="primary"), make_btn("⏹ Stop Vote", "m:stop", style="danger")],
                [make_btn("⬅️ Back", "m:home", style="primary")],
            ]
        }
    res = await tg.edit_message_text(cid, mid, text, kb)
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


async def stop_single_poll(poll_id: str, owner_uid: int) -> tuple[str, int] | None:
    fresh = await db.get_poll(poll_id, owner_id=owner_uid)
    if not fresh:
        return None
    await db.sync_counts(poll_id)
    fresh = await db.get_poll(poll_id, owner_id=owner_uid)
    if not fresh:
        return None
    top, winners = compute_winners(fresh.get("candidates", []))
    wtext = "No votes" if not winners else f"{' & '.join(w['name'] for w in winners)} ({top})"
    await db.update_poll(poll_id, {"status": "ended", "winner_text": wtext}, owner_id=owner_uid)
    updated = await refresh_poll_posts(poll_id)
    return wtext, updated


async def _send_copy_with_retry(target_id: int, from_chat_id: int, message_id: int) -> dict[str, Any]:
    res = await tg_copy_message(target_id, from_chat_id, message_id)
    if res.get("error_code") == 429:
        wait = float(res.get("parameters", {}).get("retry_after", 2))
        await asyncio.sleep(wait + 0.5)
        res = await tg_copy_message(target_id, from_chat_id, message_id)
    return res


async def _run_broadcast(
    notify_chat_id: int,
    status_msg_id: int,
    from_chat_id: int,
    src_msg_id: int,
    target: str,
) -> None:
    global _broadcast_running, _broadcast_cancel
    _broadcast_running = True
    _broadcast_cancel = False
    u_ok = u_fail = u_blocked = 0
    c_ok = c_fail = c_dead = 0
    cancelled = False
    try:
        user_ids = await db.get_broadcast_user_ids() if target in ("users", "both") else []
        chan_ids = await db.get_all_broadcast_channels() if target in ("channels", "both") else []
        total = len(user_ids) + len(chan_ids)
        done = 0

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
            if done % 25 == 0:
                await tg.edit_message_text(
                    notify_chat_id,
                    status_msg_id,
                    f"⏳ <b>Broadcast chal raha hai...</b>\nProgress: <b>{done}/{total}</b>",
                    {"inline_keyboard": [[make_btn("🛑 Stop Broadcast", "oc:bccancel", style="danger")]]},
                )
            await asyncio.sleep(0.06)

        if not cancelled:
            for cid in chan_ids:
                if _broadcast_cancel:
                    cancelled = True
                    break
                res = await _send_copy_with_retry(cid, from_chat_id, src_msg_id)
                if res.get("ok"):
                    c_ok += 1
                else:
                    desc = str(res.get("description", "")).lower()
                    if "kicked" in desc or "chat not found" in desc or "not a member" in desc:
                        c_dead += 1
                        await db.mark_bot_chat_status(cid, "left")
                    else:
                        c_fail += 1
                done += 1
                if done % 20 == 0:
                    await tg.edit_message_text(
                        notify_chat_id,
                        status_msg_id,
                        f"⏳ <b>Broadcast chal raha hai...</b>\nProgress: <b>{done}/{total}</b>",
                        {"inline_keyboard": [[make_btn("🛑 Stop Broadcast", "oc:bccancel", style="danger")]]},
                    )
                await asyncio.sleep(0.08)

        head = "🛑 <b>Broadcast Cancelled</b>" if cancelled else "✅ <b>Broadcast Complete!</b>"
        lines = [head, "━━━━━━━━━━━━━━━━━━━━━━"]
        if target in ("users", "both"):
            lines.append(f"👥 <b>Users:</b> Sent <b>{u_ok}</b> | Blocked <b>{u_blocked}</b> | Failed <b>{u_fail}</b>")
        if target in ("channels", "both"):
            lines.append(f"📢 <b>Channels:</b> Sent <b>{c_ok}</b> | Left/Dead <b>{c_dead}</b> | Failed <b>{c_fail}</b>")
        await tg.edit_message_text(
            notify_chat_id,
            status_msg_id,
            "\n".join(lines),
            {"inline_keyboard": [[make_btn("⬅️ Owner Control", "oc:home", style="primary")]]},
        )
    except Exception:
        log.exception("Broadcast error")
        await tg.send_message(notify_chat_id, "⚠️ Broadcast mein error aa gaya. Heroku logs check karo.")
    finally:
        _broadcast_running = False
        _broadcast_cancel = False


def _extract_chat_ref(msg: dict[str, Any]) -> int | str | None:
    origin = msg.get("forward_origin")
    if isinstance(origin, dict) and origin.get("type") == "channel":
        chat = origin.get("chat")
        if chat and "id" in chat:
            return int(chat["id"])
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

    await db.upsert_user(user_id, from_user.get("first_name", "User"), from_user.get("username"))

    if text.startswith("/start") or text.startswith("/panel"):
        await db.clear_state(user_id)
        if not await ensure_bot_join(chat_id, user_id):
            return
        await send_panel(chat_id, user_id)
        return

    if not await ensure_bot_join(chat_id, user_id):
        return

    st = await db.get_state(user_id)
    if text.startswith("/cancel"):
        prev = (st or {}).get("action", "")
        await db.clear_state(user_id)
        if is_owner(user_id) and (prev.startswith("ofj_") or prev.startswith("bc_")):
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
            await tg.send_message(chat_id, "<code>@username</code>, <code>-100...</code> ID bhejo ya post forward karo (cancel: /cancel).")
            return
        info = await tg.get_chat(ref)
        if not info:
            await tg.send_message(chat_id, "❌ Chat nahi mila. Bot ko us channel mein Admin/Member banao.")
            return
        cid = int(info["id"])
        bm = await tg.get_chat_member(cid, BOT_ID)
        bst = bm.get("status", "") if bm else ""
        warn = ""
        if bst not in ("administrator", "creator", "member"):
            warn = "\n⚠️ <b>Warning:</b> Bot us channel mein Admin/Member nahi hai — verify fail ho sakta hai!"
        fields: dict[str, Any] = {
            "bot_fj_chat_id": cid,
            "bot_fj_title": info.get("title") or info.get("username") or str(cid),
            "bot_fj_username": info.get("username") or "",
            "bot_fj_enabled": True,
        }
        await db.set_global(fields)
        await db.clear_state(user_id)
        await tg.send_message(chat_id, f"✅ Force Join Chat set: <b>{html.escape(fields['bot_fj_title'])}</b>{warn}")
        await show_oc_home(chat_id, user_id)
        return

    if action == "ofj_link" and is_owner(user_id):
        link = _extract_link(text)
        if not link:
            await tg.send_message(chat_id, "Valid link bhejo, jaise <code>https://t.me/+xxxx</code> ya <code>https://t.me/channel</code>.")
            return
        await db.set_global({"bot_fj_link": link})
        await db.clear_state(user_id)
        await tg.send_message(chat_id, f"✅ Force Join Link set:\n<code>{html.escape(link)}</code>")
        await show_oc_home(chat_id, user_id)
        return

    if action == "bc_compose" and is_owner(user_id):
        target = (st.get("data") or {}).get("target", "both")
        src_mid = int(msg["message_id"])
        await db.set_state(user_id, "bc_confirm", {"target": target, "from_chat_id": chat_id, "message_id": src_mid})
        u_cnt = len(await db.get_broadcast_user_ids()) if target in ("users", "both") else 0
        c_cnt = len(await db.get_all_broadcast_channels()) if target in ("channels", "both") else 0
        label = {"users": "All Users", "channels": "All Channels", "both": "Users + Channels"}.get(target, target)
        kb = {
            "inline_keyboard": [
                [make_btn("✅ Confirm & Send", "bc:send", style="success"), make_btn("❌ Cancel", "bc:cancel", style="danger")]
            ]
        }
        await tg.send_message(
            chat_id,
            f"<b>📢 Broadcast Ready</b>\n"
            f"• Target: <b>{label}</b>\n"
            f"• Users: <b>{u_cnt}</b>  •  Channels: <b>{c_cnt}</b>\n\n"
            "Upar wala message bhej dein?",
            kb,
        )
        return

    poll = await db.get_active_poll(user_id)

    if action == "new_poll":
        if not text:
            await tg.send_message(chat_id, "Poll ka title bhejo (cancel: /cancel).")
            return
        new_p = await db.create_poll(user_id, text)
        await db.update_poll(new_p["_id"], {"tagline": random.choice(TAGLINES)}, owner_id=user_id)
        await db.clear_state(user_id)
        await tg.send_message(chat_id, f"✅ Poll bana: <b>{html.escape(new_p['title'])}</b>\nAb <b>Add / Edit Naam</b> dabao.")
        await send_panel(chat_id, user_id)
        return

    if action == "add_chat":
        ref = _extract_chat_ref(msg)
        if ref is None:
            await tg.send_message(chat_id, "<code>@username</code>, <code>-100...</code> ID bhejo ya post forward karo.")
            return
        info = await tg.get_chat(ref)
        if not info:
            await tg.send_message(chat_id, "❌ Chat nahi mila. Bot ko wahan Admin banao.")
            return
        cid = int(info["id"])
        ctype = info.get("type", "channel")
        bm = await tg.get_chat_member(cid, BOT_ID)
        bstatus = bm.get("status", "") if bm else ""
        if bstatus not in ("administrator", "creator"):
            await tg.send_message(chat_id, "⚠️ Bot is chat mein Admin nahi hai.")
            return
        can_post = True if ctype != "channel" else (bstatus == "creator" or bool(bm.get("can_post_messages", False)))
        if not can_post:
            await tg.send_message(chat_id, "⚠️ <b>Post Messages</b> permission ON karo.")
            return
        if not is_owner(user_id):
            um = await tg.get_chat_member(cid, user_id)
            ustatus = um.get("status", "") if um else ""
            if ustatus not in ("administrator", "creator"):
                await tg.send_message(chat_id, "⚠️ Aap is channel/group ke Admin ya Owner nahi ho. Sirf apna channel add karo.")
                return
        title = info.get("title") or info.get("username") or str(cid)
        await db.save_chat(user_id, cid, title, info.get("username"), ctype)
        await db.upsert_bot_chat(cid, title, info.get("username"), ctype, user_id, bstatus, can_post)
        await db.clear_state(user_id)
        await tg.send_message(chat_id, f"✅ Saved: <b>{html.escape(title)}</b>")
        await send_panel(chat_id, user_id)
        return

    if action == "edit_vote_emoji":
        if text.lower() == "clear":
            await db.set_user_cfg(user_id, {"vote_emoji_text": "", "vote_emoji_id": ""})
            await db.clear_state(user_id)
            await refresh_all_live_polls(user_id)
            await tg.send_message(chat_id, "✅ Emoji hata diya.")
            await send_panel(chat_id, user_id)
            return
        parsed = _extract_emoji(msg)
        if not parsed:
            await tg.send_message(chat_id, "Koi normal emoji bhejo (jaise 🔥), <code>random</code> likho, ya <code>clear</code>.")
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
        await tg.send_message(chat_id, f"✅ Emoji set: <b>{html.escape(shown)}</b>")
        await send_panel(chat_id, user_id)
        return

    if not poll:
        await db.clear_state(user_id)
        await send_panel(chat_id, user_id)
        return

    if action == "add_candidates":
        if not text:
            await tg.send_message(chat_id, "Naam bhejo, jaise: <code>Sarkar</code>")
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
                slot = int(m.group(1))
                name = m.group(2).strip()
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
        await tg.send_message(chat_id, f"✅ {added} naam add ho gaya.")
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
        page = int(data.split(":")[2])
        await tg.answer_callback(cq_id)
        await show_oc_users(chat_id, page, msg_id)
        return

    if data.startswith("oc:chans:"):
        page = int(data.split(":")[2])
        await tg.answer_callback(cq_id)
        await show_oc_channels(chat_id, page, msg_id)
        return

    if data.startswith("oc:u:"):
        parts = data.split(":")
        t_uid, page = int(parts[2]), int(parts[3])
        await tg.answer_callback(cq_id)
        await show_oc_user_detail(chat_id, t_uid, page, msg_id)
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
            f"• By User: <code>{p.get('owner_id')}</code>",
            f"• Status: <b>{html.escape(p.get('status', 'draft').upper())}</b>  •  Total Votes: <b>{tot}</b>",
        ]
        if cands:
            lines.append("\n<b>Candidates:</b>")
            for c in cands[:15]:
                lines.append(f"  • {html.escape(c['name'])}: <b>{int(c.get('votes', 0))}</b>")
        rows: list[list[dict[str, Any]]] = []
        for pub in p.get("published", [])[:3]:
            link = _build_post_link(None, int(pub["chat_id"]), int(pub["message_id"]))
            if link:
                rows.append([make_btn(f"🔗 Post ({pub['chat_id']})", url=link, style="primary")])
        rows.append([make_btn("🗑 Delete Poll", f"oc:dpask:{pid}", style="danger")])
        rows.append([make_btn("⬅️ User Detail", f"oc:u:{p.get('owner_id', 0)}:0", style="primary")])
        await tg.edit_message_text(chat_id, msg_id, "\n".join(lines)[:3950], {"inline_keyboard": rows})
        return

    if data.startswith("oc:dpask:"):
        pid = data.split(":", 2)[2]
        p = await db.get_poll(pid)
        if not p:
            await tg.answer_callback(cq_id, "Poll nahi mila.", show_alert=True)
            return
        await tg.answer_callback(cq_id)
        kb = {"inline_keyboard": [[make_btn("✅ Haan Delete", f"oc:dpok:{pid}", style="danger"), make_btn("Cancel", f"oc:p:{pid}")]]}
        await tg.edit_message_text(chat_id, msg_id, f"User <code>{p.get('owner_id')}</code> ka poll <b>{html.escape(p['title'])}</b> delete karein?", kb)
        return

    if data.startswith("oc:dpok:"):
        pid = data.split(":", 2)[2]
        p = await db.get_poll(pid)
        if not p:
            await tg.answer_callback(cq_id, "Already deleted.", show_alert=True)
            await show_oc_stats(chat_id, msg_id)
            return
        for pub in p.get("published", []):
            await tg.delete_message(pub["chat_id"], pub["message_id"])
        oid = int(p.get("owner_id", 0))
        await db.delete_poll(pid, owner_id=None)
        if oid:
            await refresh_owner_views(oid)
        await tg.answer_callback(cq_id, "Deleted!")
        await tg.edit_message_text(
            chat_id,
            msg_id,
            f"✅ <b>{html.escape(p['title'])}</b> delete ho gaya.",
            {"inline_keyboard": [[make_btn("⬅️ User Detail", f"oc:u:{oid}:0", style="primary")]]},
        )
        return

    if data == "ofj:chat":
        await db.set_state(user_id, "ofj_chat")
        await tg.answer_callback(cq_id)
        await tg.send_message(chat_id, "Bot start Force Join channel ka <code>@username</code>, <code>-100...</code> ID bhejo ya post forward karo (cancel: /cancel):")
        return

    if data == "ofj:link":
        await db.set_state(user_id, "ofj_link")
        await tg.answer_callback(cq_id)
        await tg.send_message(chat_id, "Force Join button ka link bhejo, jaise <code>https://t.me/+xxxx</code> (cancel: /cancel):")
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
        await tg.answer_callback(cq_id, "Force Join cleared!")
        await show_oc_home(chat_id, user_id, msg_id)
        return

    if data == "oc:bc":
        if _broadcast_running:
            await tg.answer_callback(cq_id, "Ek broadcast already chal raha hai!", show_alert=True)
            return
        await tg.answer_callback(cq_id)
        u_cnt = len(await db.get_broadcast_user_ids())
        c_cnt = len(await db.get_all_broadcast_channels())
        kb = {
            "inline_keyboard": [
                [make_btn(f"👤 All Users ({u_cnt})", "bc:users", style="primary")],
                [make_btn(f"📢 All Channels ({c_cnt})", "bc:chans", style="success")],
                [make_btn("🔥 Both (Users + Channels)", "bc:both", style="danger")],
                [make_btn("⬅️ Owner Control", "oc:home")],
            ]
        }
        await tg.edit_message_text(chat_id, msg_id, "<b>📢 Broadcast Target chuno:</b>", kb)
        return

    if data in ("bc:users", "bc:chans", "bc:both"):
        if _broadcast_running:
            await tg.answer_callback(cq_id, "Ek broadcast already chal raha hai!", show_alert=True)
            return
        tmap = {"bc:users": "users", "bc:chans": "channels", "bc:both": "both"}
        await db.set_state(user_id, "bc_compose", {"target": tmap[data]})
        await tg.answer_callback(cq_id)
        await tg.send_message(chat_id, "Ab broadcast wala message bhejo (text, photo, video, caption ya sticker). Cancel: /cancel")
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
        await tg.edit_message_text(
            chat_id,
            msg_id,
            "⏳ <b>Broadcast start ho gaya hai...</b>",
            {"inline_keyboard": [[make_btn("🛑 Stop Broadcast", "oc:bccancel", style="danger")]]},
        )
        asyncio.create_task(
            _run_broadcast(chat_id, msg_id, int(d["from_chat_id"]), int(d["message_id"]), str(d["target"]))
        )
        return

    if data == "oc:bccancel":
        global _broadcast_cancel
        _broadcast_cancel = True
        await tg.answer_callback(cq_id, "Stopping broadcast...", show_alert=False)
        return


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
            member_ok = await tg.is_member(check_cid, user_id)
            if member_ok is False:
                await tg.answer_callback(cq_id, "You have not joined this channel yet! Please join first to vote.", show_alert=True)
                return
            if member_ok is None:
                await tg.answer_callback(cq_id, "Could not verify channel membership. Please try again.", show_alert=True)
                return
        res = await db.cast_vote(poll_id, user_id, slot, False)
        if res == "ok":
            await tg.answer_callback(cq_id, "✅ Verified! Vote submitted successfully.", show_alert=False)
            schedule_refresh(poll_id)
        else:
            await tg.answer_callback(cq_id, "Already voted in this poll!", show_alert=False)
        return

    await db.upsert_user(user_id, from_user.get("first_name", "User"), from_user.get("username"))

    if data == "fj:check":
        if await ensure_bot_join(chat_id, user_id, cq_id=cq_id, edit_msg_id=msg_id):
            await tg.answer_callback(cq_id, "✅ Verified! Welcome!", show_alert=False)
            await send_panel(chat_id, user_id, msg_id)
        return

    if not await ensure_bot_join(chat_id, user_id, cq_id=cq_id, edit_msg_id=msg_id):
        return

    if data.startswith(("oc:", "ofj:", "bc:")):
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

    if data == "m:new":
        _panel_views.pop(user_id, None)
        await db.set_state(user_id, "new_poll")
        await tg.answer_callback(cq_id)
        await tg.send_message(chat_id, "Poll ka title bhejo (cancel: /cancel):")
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
        rows = [[make_btn("➕ Add New Chat ID", "c:add", style="success")]]
        for ch in chats[:15]:
            rows.append([make_btn(f"{ch['title'][:24]}", "m:chats"), make_btn("🗑", f"c:del:{ch['chat_id']}", style="danger")])
        rows.append([make_btn("⬅️ Back", "m:home")])
        await tg.edit_message_text(chat_id, msg_id, "<b>📢 Mere Channels</b>", {"inline_keyboard": rows})
        return

    if data == "c:add":
        _panel_views.pop(user_id, None)
        await db.set_state(user_id, "add_chat")
        await tg.answer_callback(cq_id)
        await tg.send_message(chat_id, "Bot ko Admin banao (Post, Edit, Delete), phir <code>@username</code>, <code>-100...</code> ID bhejo ya post forward karo.")
        return

    if data.startswith("c:del:"):
        raw_cid = data.split(":")[2]
        if not raw_cid.lstrip("-").isdigit():
            await tg.answer_callback(cq_id, "Invalid chat ID.", show_alert=True)
            return
        await db.delete_chat(user_id, int(raw_cid))
        await tg.answer_callback(cq_id, "Removed.")
        chats = await db.list_chats(user_id)
        rows = [[make_btn("➕ Add New Chat ID", "c:add", style="success")]]
        for ch in chats[:15]:
            rows.append([make_btn(f"{ch['title'][:24]}", "m:chats"), make_btn("🗑", f"c:del:{ch['chat_id']}", style="danger")])
        rows.append([make_btn("⬅️ Back", "m:home")])
        await tg.edit_message_text(chat_id, msg_id, "<b>📢 Mere Channels</b>", {"inline_keyboard": rows})
        return

    if data == "m:stop":
        _panel_views.pop(user_id, None)
        await tg.answer_callback(cq_id)
        live_polls = await get_live_polls(user_id)
        if not live_polls:
            await tg.edit_message_text(chat_id, msg_id, "Abhi aapki koi live voting nahi chal rahi hai.", {"inline_keyboard": [[make_btn("⬅️ Back", "m:home", style="primary")]]})
            return
        rows = [[make_btn(f"🛑 STOP ALL ({len(live_polls)})", "stopall:ask", style="danger")]]
        for p in live_polls[:20]:
            total = sum(int(c.get("votes", 0)) for c in p.get("candidates", []))
            rows.append([make_btn(f"⏹ {p['title'][:24]} ({total} votes)", f"stopask:{p['_id']}", style="danger")])
        rows.append([make_btn("⬅️ Back", "m:home", style="primary")])
        await tg.edit_message_text(chat_id, msg_id, "<b>Kaun si voting stop karni hai?</b>", {"inline_keyboard": rows})
        return

    if data.startswith("stopask:"):
        pid = data.split(":", 1)[1]
        target_p = await db.get_poll(pid, owner_id=user_id)
        if not target_p or target_p.get("status") != "live":
            await tg.answer_callback(cq_id, "Ye poll already band hai ya aapka nahi hai.", show_alert=True)
            return
        await tg.answer_callback(cq_id)
        kb = {"inline_keyboard": [[make_btn("✅ Haan Stop Karo", f"stopok:{pid}", style="danger"), make_btn("Cancel", "m:stop")]]}
        await tg.edit_message_text(chat_id, msg_id, f"<b>{html.escape(target_p['title'])}</b> ki voting stop karein?", kb)
        return

    if data.startswith("stopok:"):
        pid = data.split(":", 1)[1]
        res = await stop_single_poll(pid, user_id)
        if not res:
            await tg.answer_callback(cq_id, "Poll nahi mila.", show_alert=True)
            await send_panel(chat_id, user_id, msg_id)
            return
        wtext, upd = res
        await tg.answer_callback(cq_id, "Voting stopped!")
        await refresh_owner_views(user_id)
        await tg.edit_message_text(chat_id, msg_id, f"⏹ <b>Voting Stopped!</b>\nWinner: <b>{html.escape(wtext)}</b>\nUpdated Posts: <b>{upd}</b>", {"inline_keyboard": [[make_btn("⬅️ Panel", "m:home", style="primary")]]})
        return

    if data == "stopall:ask":
        live_polls = await get_live_polls(user_id)
        if not live_polls:
            await tg.answer_callback(cq_id, "Koi live poll nahi hai.", show_alert=True)
            return
        await tg.answer_callback(cq_id)
        kb = {"inline_keyboard": [[make_btn(f"🛑 Haan Sab ({len(live_polls)}) Stop", "stopall:ok", style="danger"), make_btn("Cancel", "m:stop")]]}
        await tg.edit_message_text(chat_id, msg_id, f"Aapke sabhi <b>{len(live_polls)}</b> live voting posts stop karein?", kb)
        return

    if data == "stopall:ok":
        live_polls = await get_live_polls(user_id)
        stopped = 0
        for p in live_polls:
            if await stop_single_poll(p["_id"], user_id):
                stopped += 1
        await tg.answer_callback(cq_id, f"{stopped} stopped!")
        await refresh_owner_views(user_id)
        await tg.edit_message_text(chat_id, msg_id, f"🛑 <b>{stopped}</b> live poll(s) stop ho gaye!", {"inline_keyboard": [[make_btn("⬅️ Panel", "m:home", style="primary")]]})
        return

    if data == "m:delpost":
        _panel_views.pop(user_id, None)
        await tg.answer_callback(cq_id)
        polls = await db.list_polls(user_id)
        if not polls:
            await tg.edit_message_text(chat_id, msg_id, "Aapka koi post nahi hai.", {"inline_keyboard": [[make_btn("⬅️ Back", "m:home")]]})
            return
        rows = []
        for p in polls[:25]:
            tag = " • LIVE" if p.get("status") == "live" else (" • STOP" if p.get("status") == "ended" else "")
            rows.append([make_btn(f"🗑 {p['title'][:26]}{tag}", f"dpask:{p['_id']}", style="danger")])
        rows.append([make_btn("⬅️ Back", "m:home")])
        await tg.edit_message_text(chat_id, msg_id, "<b>Kaun sa post delete karna hai?</b>", {"inline_keyboard": rows})
        return

    if data.startswith("dpask:"):
        pid = data.split(":", 1)[1]
        target_p = await db.get_poll(pid, owner_id=user_id)
        if not target_p:
            await tg.answer_callback(cq_id, "Post nahi mila.", show_alert=True)
            return
        await tg.answer_callback(cq_id)
        kb = {"inline_keyboard": [[make_btn("✅ Haan Delete", f"dpok:{pid}", style="danger"), make_btn("Cancel", "m:delpost")]]}
        await tg.edit_message_text(chat_id, msg_id, f"<b>{html.escape(target_p['title'])}</b> delete karein?", kb)
        return

    if data.startswith("dpok:"):
        pid = data.split(":", 1)[1]
        target_p = await db.get_poll(pid, owner_id=user_id)
        if not target_p:
            await tg.answer_callback(cq_id, "Already deleted.", show_alert=True)
            await send_panel(chat_id, user_id, msg_id)
            return
        pub_list = target_p.get("published", [])
        del_ok = 0
        for pub in pub_list:
            if (await tg.delete_message(pub["chat_id"], pub["message_id"])).get("ok"):
                del_ok += 1
        await db.delete_poll(pid, user_id)
        await tg.answer_callback(cq_id, "Deleted!")
        await refresh_owner_views(user_id)
        await tg.edit_message_text(
            chat_id,
            msg_id,
            f"✅ <b>{html.escape(target_p['title'])}</b> delete ho gaya." + (f"\nChannel post deleted: <b>{del_ok}/{len(pub_list)}</b>" if pub_list else ""),
            {"inline_keyboard": [[make_btn("⬅️ Panel", "m:home", style="primary")]]},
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

    if data.startswith("rm:"):
        slot = int(data.split(":")[1])
        await db.remove_candidate(poll["_id"], slot, owner_id=user_id)
        await tg.answer_callback(cq_id, "Removed.")
        if poll.get("status") == "live":
            schedule_refresh(poll["_id"])
        fresh = await db.get_poll(poll["_id"], owner_id=user_id)
        await show_candidates(chat_id, user_id, fresh or poll, msg_id)
        return

    if data == "m:send":
        if not poll.get("candidates"):
            await tg.answer_callback(cq_id, "Pehle Add / Edit Naam se kam se kam 1 naam daalo!", show_alert=True)
            return
        _panel_views.pop(user_id, None)
        await tg.answer_callback(cq_id)
        chats = await db.list_chats(user_id)
        if not chats:
            await tg.edit_message_text(chat_id, msg_id, "Pehle <b>Add Chat ID</b> se apna channel add karo.", {"inline_keyboard": [[make_btn("⬅️ Back", "m:home")]]})
            return
        rows = [[make_btn(f"📤 {c['title'][:30]}", f"send:{c['chat_id']}", style="success")] for c in chats[:15]]
        rows.append([make_btn("⬅️ Back", "m:home")])
        await tg.edit_message_text(chat_id, msg_id, "<b>Channel select karo:</b>", {"inline_keyboard": rows})
        return

    if data.startswith("send:"):
        target_cid = int(data.split(":")[1])
        ch_info = await db.get_chat(user_id, target_cid)
        if not ch_info:
            await tg.answer_callback(cq_id, "Ye channel aapke account mein saved nahi hai.", show_alert=True)
            return
        await tg.answer_callback(cq_id, "Sending...")
        ucfg = await db.get_user_cfg(user_id)
        live_poll = dict(poll)
        live_poll["status"] = "live"
        text = render_poll_text(live_poll)
        kb = render_poll_keyboard(
            live_poll,
            vote_emoji_id=str(ucfg.get("vote_emoji_id") or ""),
            vote_emoji_text=str(ucfg.get("vote_emoji_text") or ""),
        )
        res = await tg.send_message(target_cid, text, kb)
        if not res.get("ok"):
            await tg.send_message(chat_id, f"❌ Fail: <code>{html.escape(str(res.get('description', 'Error')))}</code>")
            return
        sent_msg_id = int(res["result"]["message_id"])
        await db.add_published(poll["_id"], target_cid, sent_msg_id, False, owner_id=user_id)
        await refresh_owner_views(user_id)
        link = _build_post_link(ch_info, target_cid, sent_msg_id)
        kb_done = {"inline_keyboard": ([[make_btn("🔗 Post Dekho", url=link, style="primary")]] if link else []) + [[make_btn("⬅️ Panel", "m:home")]]}
        await tg.edit_message_text(chat_id, msg_id, "✅ Post live ho gaya!", kb_done)
        return


async def handle_chat_member(upd: dict[str, Any]) -> None:
    chat = upd.get("chat") or {}
    chat_id = int(chat.get("id", 0))
    old_member = upd.get("old_chat_member") or {}
    new_member = upd.get("new_chat_member") or {}
    old_st = old_member.get("status", "")
    new_st = new_member.get("status", "")
    user_id = int((new_member.get("user") or {}).get("id", 0))
    if not chat_id or not user_id:
        return
    was_in = old_st in ("member", "administrator", "creator") or (old_st == "restricted" and bool(old_member.get("is_member", False)))
    is_out = new_st in ("left", "kicked") or (new_st == "restricted" and not bool(new_member.get("is_member", False)))
    if was_in and is_out:
        for pid in await db.remove_user_votes_for_chat(chat_id, user_id):
            schedule_refresh(pid)


async def handle_my_chat_member(upd: dict[str, Any]) -> None:
    chat = upd.get("chat") or {}
    chat_id = int(chat.get("id", 0))
    ctype = chat.get("type", "")
    new_member = upd.get("new_chat_member") or {}
    new_st = new_member.get("status", "")
    actor_id = int((upd.get("from") or {}).get("id", 0))
    if not chat_id:
        return
    if ctype == "private":
        await db.set_user_blocked(chat_id, new_st == "kicked")
        return
    can_post = True if ctype != "channel" else (new_st == "creator" or bool(new_member.get("can_post_messages", False)))
    await db.upsert_bot_chat(
        chat_id,
        chat.get("title") or chat.get("username") or str(chat_id),
        chat.get("username"),
        ctype,
        actor_id or None,
        new_st,
        can_post,
    )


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
    except Exception:
        log.exception("Update error")


async def main() -> None:
    global BOT_ID, BOT_USERNAME
    await db.init(OWNER_ID)
    await tg.start()
    try:
        me = await tg.get_me()
        if not me:
            raise RuntimeError("Invalid BOT_TOKEN")
        BOT_ID = int(me["id"])
        BOT_USERNAME = me.get("username", "")
        log.info("Started as @%s (%s)", BOT_USERNAME, BOT_ID)

        offset = 0
        while True:
            updates = await tg.get_updates(offset=offset, timeout=30)
            for upd in updates:
                offset = int(upd["update_id"]) + 1
                asyncio.create_task(process_update(upd))
            if not updates:
                await asyncio.sleep(0.5)
    finally:
        for task in list(_refresh_tasks.values()):
            task.cancel()
        await tg.close()


if __name__ == "__main__":
    asyncio.run(main())
