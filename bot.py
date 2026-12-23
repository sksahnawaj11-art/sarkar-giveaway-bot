import asyncio
import html
import logging
import re
from typing import Any

from config import BOT_TOKEN, MONGO_DB_NAME, MONGO_URI, OWNER_ID
from db import Database
from tg import TelegramAPI
from ui import (
    compute_winners,
    make_btn,
    render_owner_keyboard,
    render_owner_text,
    render_poll_keyboard,
    render_poll_text,
    render_settings_keyboard,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
log = logging.getLogger("sarkar.bot")

db = Database(MONGO_URI, MONGO_DB_NAME)
tg = TelegramAPI(BOT_TOKEN)
BOT_ID = 0
BOT_USERNAME = ""
_refresh_tasks: dict[str, asyncio.Task] = {}


def is_owner(user_id: int) -> bool:
    return user_id == OWNER_ID


async def is_admin(user_id: int) -> bool:
    return user_id in await db.get_admin_ids(OWNER_ID)


async def send_panel(chat_id: int, edit_msg_id: int | None = None) -> None:
    poll = await db.get_active_poll()
    text = render_owner_text(poll)
    kb = render_owner_keyboard()
    if edit_msg_id:
        res = await tg.edit_message_text(chat_id, edit_msg_id, text, kb)
        if res.get("ok"):
            return
    await tg.send_message(chat_id, text, kb)


async def show_admins(chat_id: int, viewer_id: int, edit_msg_id: int | None = None) -> None:
    gcfg = await db.get_global()
    extra = [int(x) for x in gcfg.get("admin_ids", []) if int(x) != OWNER_ID]
    rows: list[list[dict[str, Any]]] = []
    if is_owner(viewer_id):
        rows.append([make_btn("➕ Add Admin", "adm:add", style="success")])
        for aid in extra:
            rows.append([make_btn(f"👮 {aid}", "m:admins"), make_btn("🗑", f"adm:del:{aid}", style="danger")])
    rows.append([make_btn("⬅️ Back", "m:home", style="primary")])
    lines = ["<b>👮 Admins</b>", f"Owner: <code>{OWNER_ID}</code>"]
    for aid in extra:
        lines.append(f"• <code>{aid}</code>")
    text = "\n".join(lines)
    kb = {"inline_keyboard": rows}
    if edit_msg_id:
        res = await tg.edit_message_text(chat_id, edit_msg_id, text, kb)
        if res.get("ok"):
            return
    await tg.send_message(chat_id, text, kb)


async def show_settings(chat_id: int, edit_msg_id: int | None = None) -> None:
    poll = await db.get_active_poll()
    gcfg = await db.get_global()
    fj = gcfg.get("force_join_chat") or "Not Set"
    em = gcfg.get("vote_emoji_id") or "None"
    if not poll:
        text = (
            "<b>⚙️ Settings</b>\n"
            f"Force: <code>{html.escape(str(fj))}</code>  •  Emoji: <code>{html.escape(str(em))}</code>"
        )
        kb = {
            "inline_keyboard": [
                [make_btn("📌 Force Channel", "bs:fj", style="primary"), make_btn("😀 Vote Emoji", "bs:emoji", style="primary")],
                [make_btn("📋 Switch Poll", "m:polls", style="primary"), make_btn("⬅️ Back", "m:home")],
            ]
        }
    else:
        text = (
            f"<b>⚙️ Settings — {html.escape(poll['title'])}</b>\n"
            f"Force: <code>{html.escape(str(fj))}</code>  •  Emoji: <code>{html.escape(str(em))}</code>"
        )
        kb = render_settings_keyboard(poll)
    if edit_msg_id:
        res = await tg.edit_message_text(chat_id, edit_msg_id, text, kb)
        if res.get("ok"):
            return
    await tg.send_message(chat_id, text, kb)


async def refresh_poll_posts(poll_id: str) -> int:
    poll = await db.get_poll(poll_id)
    if not poll:
        return 0
    gcfg = await db.get_global()
    text = render_poll_text(poll)
    kb = render_poll_keyboard(poll, vote_emoji_id=str(gcfg.get("vote_emoji_id") or ""))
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


async def _debounced_refresh(poll_id: str) -> None:
    try:
        await asyncio.sleep(1.5)
        await refresh_poll_posts(poll_id)
    finally:
        _refresh_tasks.pop(poll_id, None)


def schedule_refresh(poll_id: str) -> None:
    task = _refresh_tasks.get(poll_id)
    if task and not task.done():
        return
    _refresh_tasks[poll_id] = asyncio.create_task(_debounced_refresh(poll_id))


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


def _extract_emoji_id(msg: dict[str, Any]) -> str | None:
    for key in ("entities", "caption_entities"):
        for ent in msg.get(key) or []:
            if ent.get("type") == "custom_emoji" and ent.get("custom_emoji_id"):
                return str(ent["custom_emoji_id"])
    text = (msg.get("text") or "").strip()
    return text if text.isdigit() and len(text) >= 10 else None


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
            await send_panel(chat_id)
        else:
            await tg.send_message(chat_id, "Channel post par button dabakar vote do.")
        return

    if not await is_admin(user_id):
        return

    if text.startswith("/cancel"):
        await db.clear_state(user_id)
        await send_panel(chat_id)
        return

    st = await db.get_state(user_id)
    if not st:
        await send_panel(chat_id)
        return

    action = st.get("action", "")
    poll = await db.get_active_poll()

    if action == "new_poll":
        if not text:
            await tg.send_message(chat_id, "Poll ka title bhejo (cancel: /cancel).")
            return
        new_p = await db.create_poll(text)
        await db.clear_state(user_id)
        await tg.send_message(chat_id, f"✅ Ban gaya: <b>{html.escape(new_p['title'])}</b>")
        await send_panel(chat_id)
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
        title = info.get("title") or info.get("username") or str(cid)
        await db.save_chat(cid, title, info.get("username"), ctype)
        await db.clear_state(user_id)
        await tg.send_message(chat_id, f"✅ Saved: <b>{html.escape(title)}</b>")
        await send_panel(chat_id)
        return

    if action == "edit_global_fj":
        if text.lower() == "clear":
            await db.set_global({"force_join_chat": "", "force_join_chat_id": None})
            await db.clear_state(user_id)
            await tg.send_message(chat_id, "✅ Force Channel hata diya.")
            await show_settings(chat_id)
            return
        ref = _extract_chat_ref(msg)
        if ref is None:
            await tg.send_message(chat_id, "<code>@username</code>, <code>-100...</code> ID ya <code>clear</code> bhejo.")
            return
        info = await tg.get_chat(ref)
        if not info:
            await tg.send_message(chat_id, "❌ Chat nahi mila. Bot ko wahan Admin/Member rakho.")
            return
        label = f"@{info['username']}" if info.get("username") else str(info["id"])
        await db.set_global({"force_join_chat": label, "force_join_chat_id": int(info["id"])})
        await db.clear_state(user_id)
        await tg.send_message(chat_id, f"✅ Force Channel: <b>{html.escape(info.get('title', label))}</b>")
        await show_settings(chat_id)
        return

    if action == "edit_vote_emoji":
        if text.lower() == "clear":
            await db.set_global({"vote_emoji_id": ""})
            await db.clear_state(user_id)
            await tg.send_message(chat_id, "✅ Emoji hata diya.")
            for p in await db.list_polls():
                if p.get("status") == "live":
                    schedule_refresh(p["_id"])
            await show_settings(chat_id)
            return
        eid = _extract_emoji_id(msg)
        if not eid:
            await tg.send_message(chat_id, "Custom emoji bhejo ya numeric ID (hatane ke liye <code>clear</code>).")
            return
        await db.set_global({"vote_emoji_id": eid})
        await db.clear_state(user_id)
        await tg.send_message(chat_id, f"✅ Emoji saved: <code>{eid}</code>")
        for p in await db.list_polls():
            if p.get("status") == "live":
                schedule_refresh(p["_id"])
        await show_settings(chat_id)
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
        await send_panel(chat_id)
        return

    if action == "add_candidates":
        if not text:
            await tg.send_message(chat_id, "Naam bhejo, jaise: <code>Sarkar</code>")
            return
        existing_slots = {int(c["slot"]) for c in poll.get("candidates", [])}
        next_slot = max(existing_slots, default=0) + 1
        added = 0
        only_num = False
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
            if name.isdigit():
                only_num = True
            await db.upsert_candidate(poll["_id"], slot, name)
            existing_slots.add(slot)
            next_slot = slot + 1
            added += 1
        await db.clear_state(user_id)
        note = "\n<i>Tip: number ki jagah naam bhejo (jaise Sarkar).</i>" if only_num else ""
        await tg.send_message(chat_id, f"✅ {added} naam add ho gaya.{note}")
        if poll.get("status") == "live":
            schedule_refresh(poll["_id"])
        await send_panel(chat_id)
        return

    if action == "edit_title":
        if not text:
            await tg.send_message(chat_id, "Naya title bhejo.")
            return
        await db.update_poll(poll["_id"], {"title": text[:120]})
        await db.clear_state(user_id)
        if poll.get("status") == "live":
            schedule_refresh(poll["_id"])
        await show_settings(chat_id)
        return

    if action == "edit_desc":
        if not text:
            await tg.send_message(chat_id, "Note bhejo ya <code>clear</code>.")
            return
        val = "" if text.lower() == "clear" else text[:400]
        await db.update_poll(poll["_id"], {"description": val})
        await db.clear_state(user_id)
        if poll.get("status") == "live":
            schedule_refresh(poll["_id"])
        await show_settings(chat_id)
        return

    if action == "edit_photo":
        if text.lower() == "clear":
            await db.update_poll(poll["_id"], {"photo_file_id": None})
            await db.clear_state(user_id)
            await show_settings(chat_id)
            return
        photos = msg.get("photo")
        if not photos:
            await tg.send_message(chat_id, "Photo bhejo ya <code>clear</code>.")
            return
        await db.update_poll(poll["_id"], {"photo_file_id": photos[-1]["file_id"]})
        await db.clear_state(user_id)
        await tg.send_message(chat_id, "✅ Banner saved.")
        await show_settings(chat_id)


async def handle_callback(cq: dict[str, Any]) -> None:
    cq_id = cq["id"]
    user_id = int(cq["from"]["id"])
    data = cq.get("data", "")
    msg = cq.get("message") or {}
    chat_id = int(msg.get("chat", {}).get("id", 0))
    msg_id = int(msg.get("message_id", 0))

    if data.startswith("ended:"):
        await tg.answer_callback(cq_id, "Voting khatam ho chuki hai.", show_alert=True)
        return

    if data.startswith("v:"):
        parts = data.split(":")
        if len(parts) != 3 or not parts[2].isdigit():
            await tg.answer_callback(cq_id, "Invalid button.", show_alert=True)
            return
        poll_id, slot = parts[1], int(parts[2])
        poll = await db.get_poll(poll_id)
        if not poll:
            await tg.answer_callback(cq_id, "Poll delete ho chuka hai.", show_alert=True)
            return
        if poll.get("status") == "draft":
            await tg.answer_callback(cq_id, "Ye preview hai.", show_alert=True)
            return
        if poll.get("status") != "live":
            await tg.answer_callback(cq_id, "Voting khatam ho chuki hai.", show_alert=True)
            return

        cand = next((c for c in poll.get("candidates", []) if int(c["slot"]) == slot), None)
        if not cand:
            await tg.answer_callback(cq_id, "Naam list se hat chuka hai.", show_alert=True)
            return

        if poll.get("force_join", True):
            gcfg = await db.get_global()
            target = (
                poll.get("force_join_chat_id")
                or poll.get("force_join_chat")
                or gcfg.get("force_join_chat_id")
                or gcfg.get("force_join_chat")
                or chat_id
            )
            member_ok = await tg.is_member(target, user_id)
            if member_ok is False:
                fj_label = poll.get("force_join_chat") or gcfg.get("force_join_chat") or "channel"
                await tg.answer_callback(cq_id, f"Pehle {fj_label} join karo!", show_alert=True)
                return

        res = await db.cast_vote(poll_id, user_id, slot, bool(poll.get("allow_change", False)))
        if res == "ok":
            await tg.answer_callback(cq_id, f"✅ Vote: {cand['name']}", show_alert=True)
            schedule_refresh(poll_id)
        elif res == "changed":
            await tg.answer_callback(cq_id, f"♻️ Changed: {cand['name']}", show_alert=True)
            schedule_refresh(poll_id)
        elif res == "same":
            await tg.answer_callback(cq_id, f"Pehle hi {cand['name']} ko vote diya hai.", show_alert=True)
        else:
            await tg.answer_callback(cq_id, "Aap pehle hi vote de chuke ho!", show_alert=True)
        return

    if not await is_admin(user_id):
        await tg.answer_callback(cq_id, "Sirf owner/admin.", show_alert=True)
        return

    if data == "m:home":
        await db.clear_state(user_id)
        await tg.answer_callback(cq_id)
        await send_panel(chat_id, msg_id)
        return

    if data == "m:new":
        await db.set_state(user_id, "new_poll")
        await tg.answer_callback(cq_id)
        await tg.send_message(chat_id, "Poll ka title bhejo (cancel: /cancel):")
        return

    if data == "m:set":
        await tg.answer_callback(cq_id)
        await show_settings(chat_id, msg_id)
        return

    if data == "m:polls":
        await tg.answer_callback(cq_id)
        polls = await db.list_polls()
        active_id = await db.get_active_poll_id()
        if not polls:
            await tg.edit_message_text(chat_id, msg_id, "Koi poll nahi hai.", {"inline_keyboard": [[make_btn("⬅️ Back", "m:set")]]})
            return
        rows = []
        for p in polls[:20]:
            mark = "✅ " if p["_id"] == active_id else ""
            rows.append([make_btn(f"{mark}{p['title'][:28]} ({p['status'].upper()})", f"p:{p['_id']}:sel", style="primary" if mark else None)])
        rows.append([make_btn("⬅️ Back", "m:set")])
        await tg.edit_message_text(chat_id, msg_id, "<b>📋 Switch Poll</b>", {"inline_keyboard": rows})
        return

    if data.startswith("p:") and data.endswith(":sel"):
        pid = data.split(":")[1]
        await db.set_active_poll_id(pid)
        await tg.answer_callback(cq_id, "Switched.")
        await send_panel(chat_id, msg_id)
        return

    if data == "m:chats":
        await tg.answer_callback(cq_id)
        chats = await db.list_chats()
        rows = [[make_btn("➕ Add Channel", "c:add", style="success")]]
        for ch in chats[:15]:
            rows.append([make_btn(f"{ch['title'][:24]}", "m:chats"), make_btn("🗑", f"c:del:{ch['chat_id']}", style="danger")])
        rows.append([make_btn("⬅️ Back", "m:home")])
        await tg.edit_message_text(chat_id, msg_id, "<b>📢 Channels</b>", {"inline_keyboard": rows})
        return

    if data == "c:add":
        await db.set_state(user_id, "add_chat")
        await tg.answer_callback(cq_id)
        await tg.send_message(chat_id, "Bot ko Admin banao, phir <code>@username</code>, <code>-100...</code> ID bhejo ya post forward karo.")
        return

    if data.startswith("c:del:"):
        cid = int(data.split(":")[2])
        await db.delete_chat(cid)
        await tg.answer_callback(cq_id, "Removed.")
        chats = await db.list_chats()
        rows = [[make_btn("➕ Add Channel", "c:add", style="success")]]
        for ch in chats[:15]:
            rows.append([make_btn(f"{ch['title'][:24]}", "m:chats"), make_btn("🗑", f"c:del:{ch['chat_id']}", style="danger")])
        rows.append([make_btn("⬅️ Back", "m:home")])
        await tg.edit_message_text(chat_id, msg_id, "<b>📢 Channels</b>", {"inline_keyboard": rows})
        return

    if data == "m:delpost":
        await tg.answer_callback(cq_id)
        polls = await db.list_polls()
        if not polls:
            await tg.edit_message_text(chat_id, msg_id, "Delete karne ke liye koi post nahi hai.", {"inline_keyboard": [[make_btn("⬅️ Back", "m:home")]]})
            return
        rows = []
        for p in polls[:25]:
            tag = " • LIVE" if p.get("published") else ""
            rows.append([make_btn(f"🗑 {p['title'][:28]}{tag}", f"dpask:{p['_id']}", style="danger")])
        rows.append([make_btn("⬅️ Back", "m:home")])
        await tg.edit_message_text(chat_id, msg_id, "<b>Kaun sa post delete karna hai?</b>", {"inline_keyboard": rows})
        return

    if data.startswith("dpask:"):
        pid = data.split(":", 1)[1]
        target_p = await db.get_poll(pid)
        if not target_p:
            await tg.answer_callback(cq_id, "Post nahi mila.", show_alert=True)
            return
        await tg.answer_callback(cq_id)
        kb = {
            "inline_keyboard": [
                [make_btn("✅ Haan Delete Karo", f"dpok:{pid}", style="danger"), make_btn("Cancel", "m:delpost")],
            ]
        }
        await tg.edit_message_text(
            chat_id,
            msg_id,
            f"<b>{html.escape(target_p['title'])}</b> ka channel post aur poll delete karein?",
            kb,
        )
        return

    if data.startswith("dpok:"):
        pid = data.split(":", 1)[1]
        target_p = await db.get_poll(pid)
        if not target_p:
            await tg.answer_callback(cq_id, "Already deleted.", show_alert=True)
            await send_panel(chat_id, msg_id)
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
        await db.delete_poll(pid)
        await tg.answer_callback(cq_id, "Deleted!")
        msg_txt = f"✅ <b>{html.escape(target_p['title'])}</b> delete ho gaya."
        if pub_list:
            msg_txt += f"\nChannel post deleted: <b>{del_ok}/{len(pub_list)}</b>"
        if errs:
            msg_txt += f"\nNote: <code>{html.escape(errs[0][:120])}</code>"
        await tg.edit_message_text(chat_id, msg_id, msg_txt, {"inline_keyboard": [[make_btn("⬅️ Panel", "m:home", style="primary")]]})
        return

    if data == "bs:fj":
        await db.set_state(user_id, "edit_global_fj")
        await tg.answer_callback(cq_id)
        await tg.send_message(chat_id, "Force Channel <code>@username</code> / <code>-100...</code> ID bhejo (hatane ke liye <code>clear</code>):")
        return

    if data == "bs:emoji":
        await db.set_state(user_id, "edit_vote_emoji")
        await tg.answer_callback(cq_id)
        await tg.send_message(chat_id, "Custom Emoji ya ID bhejo (hatane ke liye <code>clear</code>):")
        return

    if data == "m:admins":
        await tg.answer_callback(cq_id)
        await show_admins(chat_id, user_id, msg_id)
        return

    if data == "adm:add":
        if not is_owner(user_id):
            await tg.answer_callback(cq_id, "Sirf Owner.", show_alert=True)
            return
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
        await tg.answer_callback(cq_id, "Removed.")
        await show_admins(chat_id, user_id, msg_id)
        return

    poll = await db.get_active_poll()
    if not poll:
        await tg.answer_callback(cq_id, "Pehle Naya Poll banao!", show_alert=True)
        return

    if data == "m:addc":
        await db.set_state(user_id, "add_candidates")
        await tg.answer_callback(cq_id)
        await tg.send_message(
            chat_id,
            "<b>Naam bhejo</b> (ek line = ek naam):\n<code>Sarkar\nRahul</code>\n"
            "(Position set karni ho to: <code>1 - Sarkar</code>)\nCancel: /cancel",
        )
        return

    if data == "m:prev":
        await tg.answer_callback(cq_id)
        if not poll.get("candidates"):
            await tg.send_message(chat_id, "Pehle Add Naam se naam daalo.")
            return
        gcfg = await db.get_global()
        preview_poll = dict(poll)
        preview_poll["status"] = "draft"
        text = render_poll_text(preview_poll)
        kb = render_poll_keyboard(preview_poll, vote_emoji_id=str(gcfg.get("vote_emoji_id") or ""))
        if poll.get("photo_file_id"):
            await tg.send_photo(chat_id, poll["photo_file_id"], text, kb)
        else:
            await tg.send_message(chat_id, text, kb)
        return

    if data == "m:send":
        await tg.answer_callback(cq_id)
        if not poll.get("candidates"):
            await tg.send_message(chat_id, "Pehle Add Naam se naam daalo.")
            return
        chats = await db.list_chats()
        if not chats:
            await tg.send_message(chat_id, "Pehle Channels mein channel add karo.")
            return
        rows = [[make_btn(f"📤 {c['title'][:30]}", f"send:{c['chat_id']}", style="success")] for c in chats[:15]]
        rows.append([make_btn("⬅️ Back", "m:home")])
        await tg.edit_message_text(chat_id, msg_id, "<b>Channel select karo:</b>", {"inline_keyboard": rows})
        return

    if data.startswith("send:"):
        target_cid = int(data.split(":")[1])
        await tg.answer_callback(cq_id, "Sending...")
        gcfg = await db.get_global()
        live_poll = dict(poll)
        live_poll["status"] = "live"
        text = render_poll_text(live_poll)
        kb = render_poll_keyboard(live_poll, vote_emoji_id=str(gcfg.get("vote_emoji_id") or ""))
        has_photo = bool(poll.get("photo_file_id"))
        if has_photo:
            res = await tg.send_photo(target_cid, poll["photo_file_id"], text, kb)
        else:
            res = await tg.send_message(target_cid, text, kb)
        if not res.get("ok"):
            await tg.send_message(chat_id, f"❌ Fail: <code>{html.escape(str(res.get('description', 'Error')))}</code>")
            return
        sent_msg_id = int(res["result"]["message_id"])
        await db.add_published(poll["_id"], target_cid, sent_msg_id, has_photo)
        ch_info = await db.get_chat(target_cid)
        link = _build_post_link(ch_info, target_cid, sent_msg_id)
        kb_done = {"inline_keyboard": ([[make_btn("🔗 Post Dekho", url=link, style="primary")]] if link else []) + [[make_btn("⬅️ Panel", "m:home")]]}
        await tg.edit_message_text(chat_id, msg_id, "✅ Post live ho gaya!", kb_done)
        return

    if data.startswith("tog:"):
        key = data.split(":")[1]
        if key == "layout":
            await db.update_poll(poll["_id"], {"layout": 2 if int(poll.get("layout", 1)) == 1 else 1})
        elif key in ("force_join", "allow_change", "auto_remove_leave", "show_counts", "fancy_font"):
            await db.update_poll(poll["_id"], {key: not bool(poll.get(key, False))})
        await tg.answer_callback(cq_id, "Updated.")
        if poll.get("status") == "live":
            schedule_refresh(poll["_id"])
        await show_settings(chat_id, msg_id)
        return

    if data == "st:title":
        await db.set_state(user_id, "edit_title")
        await tg.answer_callback(cq_id)
        await tg.send_message(chat_id, "Naya title bhejo:")
        return

    if data == "st:desc":
        await db.set_state(user_id, "edit_desc")
        await tg.answer_callback(cq_id)
        await tg.send_message(chat_id, "Chhota note bhejo (hatane ke liye <code>clear</code>):")
        return

    if data == "st:photo":
        await db.set_state(user_id, "edit_photo")
        await tg.answer_callback(cq_id)
        await tg.send_message(chat_id, "Banner photo bhejo (hatane ke liye <code>clear</code>):")
        return

    if data == "st:manage":
        await tg.answer_callback(cq_id)
        cands = sorted(poll.get("candidates", []), key=lambda x: x["slot"])
        if not cands:
            await tg.edit_message_text(chat_id, msg_id, "List khali hai.", {"inline_keyboard": [[make_btn("⬅️ Back", "m:set")]]})
            return
        rows = [[make_btn(f"{c['name']} • {c.get('votes', 0)}", "st:manage"), make_btn("🗑", f"rm:{c['slot']}", style="danger")] for c in cands]
        rows.append([make_btn("⬅️ Back", "m:set")])
        await tg.edit_message_text(chat_id, msg_id, "<b>👥 List</b>", {"inline_keyboard": rows})
        return

    if data.startswith("rm:"):
        slot = int(data.split(":")[1])
        await db.remove_candidate(poll["_id"], slot)
        await tg.answer_callback(cq_id, "Removed.")
        if poll.get("status") == "live":
            schedule_refresh(poll["_id"])
        updated_poll = await db.get_poll(poll["_id"])
        cands = sorted((updated_poll or poll).get("candidates", []), key=lambda x: x["slot"])
        rows = [[make_btn(f"{c['name']} • {c.get('votes', 0)}", "st:manage"), make_btn("🗑", f"rm:{c['slot']}", style="danger")] for c in cands]
        rows.append([make_btn("⬅️ Back", "m:set")])
        await tg.edit_message_text(chat_id, msg_id, "<b>👥 List</b>", {"inline_keyboard": rows})
        return

    if data == "st:resetask":
        await tg.answer_callback(cq_id)
        kb = {"inline_keyboard": [[make_btn("✅ Zero Karo", "st:resetok", style="danger"), make_btn("Cancel", "m:set")]]}
        await tg.edit_message_text(chat_id, msg_id, "Saare votes 0 karein?", kb)
        return

    if data == "st:resetok":
        await db.reset_votes(poll["_id"])
        await tg.answer_callback(cq_id, "Votes reset.")
        if poll.get("status") == "live":
            schedule_refresh(poll["_id"])
        await show_settings(chat_id, msg_id)
        return

    if data == "m:lb":
        await tg.answer_callback(cq_id)
        cands = sorted(poll.get("candidates", []), key=lambda x: (-int(x.get("votes", 0)), int(x["slot"])))
        lines = [f"<b>📊 {html.escape(poll['title'])}</b>"]
        for idx, c in enumerate(cands, 1):
            lines.append(f"{idx}. {html.escape(c['name'])} — <b>{c.get('votes', 0)}</b>")
        kb = {"inline_keyboard": [[make_btn("🔄 Refresh", "m:lb", style="primary"), make_btn("⬅️ Back", "m:set")]]}
        await tg.edit_message_text(chat_id, msg_id, "\n".join(lines), kb)
        return

    if data == "m:ref":
        await tg.answer_callback(cq_id, "Refreshing...")
        cnt = await refresh_poll_posts(poll["_id"])
        await tg.send_message(chat_id, f"🔄 Updated: <b>{cnt}</b> post(s).")
        return

    if data == "m:end":
        await tg.answer_callback(cq_id)
        kb = {"inline_keyboard": [[make_btn("🏁 Haan End Karo", "m:endok", style="danger"), make_btn("Cancel", "m:home")]]}
        await tg.edit_message_text(chat_id, msg_id, f"<b>{html.escape(poll['title'])}</b> ki voting lock karein?", kb)
        return

    if data == "m:endok":
        await db.sync_counts(poll["_id"])
        fresh = await db.get_poll(poll["_id"])
        top, winners = compute_winners((fresh or poll).get("candidates", []))
        wtext = "No votes" if not winners else f"{' & '.join(w['name'] for w in winners)} ({top})"
        await db.update_poll(poll["_id"], {"status": "ended", "winner_text": wtext})
        cnt = await refresh_poll_posts(poll["_id"])
        await tg.answer_callback(cq_id, "Ended!")
        await tg.edit_message_text(
            chat_id,
            msg_id,
            f"🏁 Winner: <b>{html.escape(wtext)}</b>",
            {"inline_keyboard": [[make_btn("⬅️ Panel", "m:home", style="primary")]]},
        )


async def handle_chat_member(upd: dict[str, Any]) -> None:
    chat = upd.get("chat") or {}
    chat_id = int(chat.get("id", 0))
    old_st = (upd.get("old_chat_member") or {}).get("status", "")
    new_member = upd.get("new_chat_member") or {}
    new_st = new_member.get("status", "")
    user_id = int((new_member.get("user") or {}).get("id", 0))
    if not chat_id or not user_id:
        return
    if old_st in ("member", "administrator", "restricted", "creator") and new_st in ("left", "kicked"):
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
    await db.init()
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
