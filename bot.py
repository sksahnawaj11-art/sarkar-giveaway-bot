import asyncio
import html
import logging
import random
import re
from typing import Any

from config import BOT_TOKEN, MONGO_DB_NAME, MONGO_URI, OWNER_ID
from db import Database
from tg import TelegramAPI
from ui import (
    TAGLINES,
    compute_winners,
    make_btn,
    render_live_text,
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


def is_owner(user_id: int) -> bool:
    return user_id == OWNER_ID


async def is_admin(user_id: int) -> bool:
    return user_id in await db.get_admin_ids(OWNER_ID)


async def get_live_polls(owner_id: int) -> list[dict[str, Any]]:
    polls = await db.list_polls(owner_id)
    return [p for p in polls if p.get("status") == "live"]


async def send_panel(chat_id: int, user_id: int, edit_msg_id: int | None = None) -> None:
    poll = await db.get_active_poll(user_id)
    live_polls = await get_live_polls(user_id)
    text = render_owner_text(poll, live_polls)
    kb = render_owner_keyboard(show_admins=is_owner(user_id))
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


async def show_admins(chat_id: int, viewer_id: int, edit_msg_id: int | None = None) -> None:
    _panel_views.pop(viewer_id, None)
    if not is_owner(viewer_id):
        return
    gcfg = await db.get_global()
    extra = [int(x) for x in gcfg.get("admin_ids", []) if int(x) != OWNER_ID]
    rows: list[list[dict[str, Any]]] = [[make_btn("➕ Add Admin", "adm:add", style="success")]]
    for aid in extra:
        rows.append([make_btn(f"👮 {aid}", "m:admins"), make_btn("🗑", f"adm:del:{aid}", style="danger")])
    rows.append([make_btn("⬅️ Back", "m:home", style="primary")])
    lines = ["<b>👮 Admins</b>", f"Owner: <code>{OWNER_ID}</code>"]
    for aid in extra:
        lines.append(f"• <code>{aid}</code>")
    kb = {"inline_keyboard": rows}
    if edit_msg_id:
        res = await tg.edit_message_text(chat_id, edit_msg_id, "\n".join(lines), kb)
        if res.get("ok"):
            return
    await tg.send_message(chat_id, "\n".join(lines), kb)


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
        kb = render_owner_keyboard(show_admins=is_owner(owner_uid))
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


def _extract_user_id(msg: dict[str, Any]) -> int | None:
    origin = msg.get("forward_origin")
    if isinstance(origin, dict) and origin.get("type") == "user":
        su = origin.get("sender_user")
        if isinstance(su, dict) and "id" in su:
            return int(su["id"])
    fuser = msg.get("forward_from")
    if isinstance(fuser, dict) and "id" in fuser:
        return int(fuser["id"])
    text = (msg.get("text") or "").strip()
    return int(text) if text.isdigit() else None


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
    user_id = int((msg.get("from") or {}).get("id", 0))
    chat_id = int(chat.get("id", 0))
    text = (msg.get("text") or "").strip()

    if text.startswith("/start") or text.startswith("/panel"):
        if await is_admin(user_id):
            await db.clear_state(user_id)
            await send_panel(chat_id, user_id)
        else:
            await tg.send_message(chat_id, "Channel post par green button dabakar vote do.")
        return

    if not await is_admin(user_id):
        return

    if text.startswith("/cancel"):
        await db.clear_state(user_id)
        await send_panel(chat_id, user_id)
        return

    st = await db.get_state(user_id)
    if not st:
        await send_panel(chat_id, user_id)
        return

    action = st.get("action", "")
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
        if ctype == "channel" and bstatus == "administrator" and not bm.get("can_post_messages", False):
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

    if action == "add_admin":
        if not is_owner(user_id):
            await db.clear_state(user_id)
            return
        new_uid = _extract_user_id(msg)
        if not new_uid or new_uid <= 0:
            await tg.send_message(chat_id, "User ID bhejo ya uska message forward karo.")
            return
        if new_uid != OWNER_ID:
            await db.add_admin(new_uid)
        await db.clear_state(user_id)
        await tg.send_message(chat_id, f"✅ Admin added: <code>{new_uid}</code>")
        await show_admins(chat_id, user_id)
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


async def handle_callback(cq: dict[str, Any]) -> None:
    cq_id = cq["id"]
    user_id = int(cq["from"]["id"])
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

        pub_cids = [int(p["chat_id"]) for p in poll.get("published", [])]
        if not pub_cids:
            pub_cids = [chat_id]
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

    if not await is_admin(user_id):
        await tg.answer_callback(cq_id, "Sirf owner/admin.", show_alert=True)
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
            await tg.edit_message_text(
                chat_id,
                msg_id,
                "Abhi aapki koi live voting nahi chal rahi hai.",
                {"inline_keyboard": [[make_btn("⬅️ Back", "m:home", style="primary")]]},
            )
            return
        rows = [[make_btn(f"🛑 STOP ALL ({len(live_polls)})", "stopall:ask", style="danger")]]
        for p in live_polls[:20]:
            total = sum(int(c.get("votes", 0)) for c in p.get("candidates", []))
            rows.append([make_btn(f"⏹ {p['title'][:24]} ({total} votes)", f"stopask:{p['_id']}", style="danger")])
        rows.append([make_btn("⬅️ Back", "m:home", style="primary")])
        await tg.edit_message_text(chat_id, msg_id, "<b>Kaun si voting stop karni hai?</b>", {"inline_keyboard": rows})
        return

    if data.startswith("stopask:"):
        _panel_views.pop(user_id, None)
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
        await tg.edit_message_text(
            chat_id,
            msg_id,
            f"⏹ <b>Voting Stopped!</b>\nWinner: <b>{html.escape(wtext)}</b>\nUpdated Posts: <b>{upd}</b>",
            {"inline_keyboard": [[make_btn("⬅️ Panel", "m:home", style="primary")]]},
        )
        return

    if data == "stopall:ask":
        _panel_views.pop(user_id, None)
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
        await tg.edit_message_text(
            chat_id,
            msg_id,
            f"🛑 <b>{stopped}</b> live poll(s) stop ho gaye!",
            {"inline_keyboard": [[make_btn("⬅️ Panel", "m:home", style="primary")]]},
        )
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
        errs: list[str] = []
        for pub in pub_list:
            res = await tg.delete_message(pub["chat_id"], pub["message_id"])
            if res.get("ok"):
                del_ok += 1
            else:
                errs.append(str(res.get("description", "Error")))
        await db.delete_poll(pid, user_id)
        await tg.answer_callback(cq_id, "Deleted!")
        await refresh_owner_views(user_id)
        msg_txt = f"✅ <b>{html.escape(target_p['title'])}</b> delete ho gaya."
        if pub_list:
            msg_txt += f"\nChannel post deleted: <b>{del_ok}/{len(pub_list)}</b>"
        if errs:
            msg_txt += f"\nNote: <code>{html.escape(errs[0][:120])}</code>"
        await tg.edit_message_text(chat_id, msg_id, msg_txt, {"inline_keyboard": [[make_btn("⬅️ Panel", "m:home", style="primary")]]})
        return

    if data == "m:admins":
        if not is_owner(user_id):
            await tg.answer_callback(cq_id, "Sirf Main Owner admins manage kar sakta hai.", show_alert=True)
            return
        await tg.answer_callback(cq_id)
        await show_admins(chat_id, user_id, msg_id)
        return

    if data == "adm:add":
        if not is_owner(user_id):
            await tg.answer_callback(cq_id, "Sirf Owner.", show_alert=True)
            return
        _panel_views.pop(user_id, None)
        await db.set_state(user_id, "add_admin")
        await tg.answer_callback(cq_id)
        await tg.send_message(chat_id, "Admin ka numeric User ID bhejo ya message forward karo:")
        return

    if data.startswith("adm:del:"):
        if not is_owner(user_id):
            await tg.answer_callback(cq_id, "Sirf Owner.", show_alert=True)
            return
        rm_uid = int(data.split(":")[2])
        if rm_uid != OWNER_ID:
            await db.remove_admin(rm_uid)
            _panel_views.pop(rm_uid, None)
            await db.clear_state(rm_uid)
        await tg.answer_callback(cq_id, "Removed.")
        await show_admins(chat_id, user_id, msg_id)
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
    was_in = old_st in ("member", "administrator", "creator") or (
        old_st == "restricted" and bool(old_member.get("is_member", False))
    )
    is_out = new_st in ("left", "kicked") or (
        new_st == "restricted" and not bool(new_member.get("is_member", False))
    )
    if was_in and is_out:
        affected = await db.remove_user_votes_for_chat(chat_id, user_id)
        for pid in affected:
            schedule_refresh(pid)


async def process_update(upd: dict[str, Any]) -> None:
    try:
        if "callback_query" in upd:
            await handle_callback(upd["callback_query"])
        elif "message" in upd:
            await handle_message(upd["message"])
        elif "chat_member" in upd:
            await handle_chat_member(upd["chat_member"])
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
