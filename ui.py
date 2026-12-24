import html
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))
TITLE_EMOJI = "✨"
OWNER_DISPLAY_NAME = "Ｓ⋏ ᰻⃪᱂ །༨ ⋏ ᰻⃪᱂"
OWNER_DM_URL = "https://t.me/Sarkar_owner1k"

TAGLINES = [
    "Vote for your favourite!",
    "Join & vote your favourite!",
    "Support your favourite • Vote now!",
    "Giveaway Vote • Cast your vote!",
    "Tap below & vote your favourite!",
]


def owner_link() -> str:
    return f'<a href="{OWNER_DM_URL}">{html.escape(OWNER_DISPLAY_NAME)}</a>'


def promoted_line() -> str:
    return f"ᴘʀᴏᴍᴏᴛᴇᴅ ʙʏ {owner_link()}"


def fmt_date(ts: int) -> str:
    if not ts:
        return "N/A"
    return datetime.fromtimestamp(int(ts), tz=IST).strftime("%d %b %Y")


def fmt_ist(ts: int) -> str:
    if not ts:
        return "N/A"
    return datetime.fromtimestamp(int(ts), tz=IST).strftime("%d %b %Y, %I:%M %p IST")


def _ends_with_emoji(text: str) -> bool:
    for ch in reversed(text.strip()):
        if ch in ("\ufe0f", "\u200d") or unicodedata.category(ch) == "Mn":
            continue
        if 0x1F3FB <= ord(ch) <= 0x1F3FF:
            continue
        return unicodedata.category(ch) == "So" or ord(ch) >= 0x1F300
    return False


def _make_border(text: str) -> str:
    width = 0.0
    for ch in text:
        cat = unicodedata.category(ch)
        if cat in ("Mn", "Cf") or ch in ("\ufe0f", "\u200d"):
            continue
        if cat == "So" or ord(ch) >= 0x1F300:
            width += 1.4
        elif ch == " ":
            width += 0.5
        elif ch in "iIl1!.,:;|'":
            width += 0.6
        elif ch in "WMwm":
            width += 1.4
        elif ch.isupper():
            width += 1.05
        elif ch.isdigit():
            width += 0.9
        else:
            width += 0.8
    return "━" * max(6, min(22, round(width)))


def make_btn(
    text: str,
    callback_data: str | None = None,
    url: str | None = None,
    style: str | None = None,
    emoji_id: str | None = None,
) -> dict[str, Any]:
    btn: dict[str, Any] = {"text": text}
    if callback_data:
        btn["callback_data"] = callback_data
    elif url:
        btn["url"] = url
    if style:
        btn["style"] = style
    if emoji_id:
        btn["icon_custom_emoji_id"] = emoji_id
    return btn


def compute_winners(candidates: list[dict[str, Any]]) -> tuple[int, list[dict[str, Any]]]:
    if not candidates:
        return 0, []
    top = max(int(c.get("votes", 0)) for c in candidates)
    if top <= 0:
        return 0, []
    return top, [c for c in candidates if int(c.get("votes", 0)) == top]


def get_poll_tagline(poll: dict[str, Any]) -> str:
    saved = (poll.get("tagline") or "").strip()
    if saved:
        return saved
    seed = sum(ord(ch) for ch in str(poll.get("_id", "")))
    return TAGLINES[seed % len(TAGLINES)]


def render_poll_text(poll: dict[str, Any]) -> str:
    raw_title = (poll.get("title") or "Vote").strip() or "Vote"
    display_title = raw_title if _ends_with_emoji(raw_title) else f"{raw_title} {TITLE_EMOJI}"
    border = _make_border(display_title)
    safe_title = html.escape(display_title)

    if poll.get("status") == "ended":
        top, winners = compute_winners(poll.get("candidates", []))
        if winners:
            wnames = html.escape(" & ".join(w["name"] for w in winners))
            body = f"<blockquote><i>ᴠᴏᴛɪɴɢ ꜱᴛᴏᴘᴘᴇᴅ • 🏆 {wnames} ({top})</i></blockquote>"
        else:
            body = "<blockquote><i>ᴠᴏᴛɪɴɢ ꜱᴛᴏᴘᴘᴇᴅ</i></blockquote>"
    else:
        tagline = html.escape(get_poll_tagline(poll))
        body = f"<blockquote><i>{tagline}</i></blockquote>"

    return f"<b>{safe_title}</b>\n{border}\n{body}"


def render_poll_keyboard(
    poll: dict[str, Any],
    vote_emoji_id: str = "",
    vote_emoji_text: str = "",
) -> dict[str, Any]:
    poll_id = poll["_id"]
    status = poll.get("status", "draft")
    cands = sorted(poll.get("candidates", []), key=lambda x: x["slot"])
    eid = vote_emoji_id.strip() or None
    etext = vote_emoji_text.strip()

    top, winners = compute_winners(cands)
    win_slots = {w["slot"] for w in winners} if status == "ended" and top > 0 else set()

    rows: list[list[dict[str, Any]]] = []
    for c in cands:
        slot = int(c["slot"])
        votes = int(c.get("votes", 0))
        if status == "ended":
            is_win = slot in win_slots
            label = f"🏆 {c['name']} • {votes}" if is_win else f"{c['name']} • {votes}"
            rows.append([make_btn(label, callback_data=f"ended:{poll_id}", style="success" if is_win else None)])
        else:
            label = f"{c['name']} • {votes}"
            if not eid and etext:
                label = f"{etext} {label}"
            rows.append([make_btn(label, callback_data=f"v:{poll_id}:{slot}", style="success", emoji_id=eid)])
    return {"inline_keyboard": rows}


def render_live_text(live_polls: list[dict[str, Any]]) -> str:
    if not live_polls:
        return (
            "📊 <b>ʟɪᴠᴇ ᴠᴏᴛᴇꜱ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "<blockquote>ᴀʙʜɪ ᴀᴀᴘᴋɪ ᴋᴏɪ ʟɪᴠᴇ ᴠᴏᴛɪɴɢ ɴᴀʜɪ ᴄʜᴀʟ ʀᴀʜɪ ʜᴀɪ.</blockquote>"
        )
    lines = ["📊 <b>ʟɪᴠᴇ ʀᴜɴɴɪɴɢ ᴠᴏᴛᴇꜱ</b>", "━━━━━━━━━━━━━━━━━━━━━━"]
    for p in live_polls[:12]:
        cands = sorted(p.get("candidates", []), key=lambda x: (-int(x.get("votes", 0)), int(x["slot"])))
        total = sum(int(c.get("votes", 0)) for c in cands)
        lines.append(f"\n🟢 <b>{html.escape(p['title'])}</b> — <b>{total}</b> ᴠᴏᴛᴇꜱ")
        for c in cands[:8]:
            lines.append(f"  • {html.escape(c['name'])}: <b>{int(c.get('votes', 0))}</b>")
    if len(live_polls) > 12:
        lines.append(f"\n<i>+{len(live_polls) - 12} ᴀᴜʀ ʟɪᴠᴇ ᴘᴏʟʟꜱ</i>")
    lines.append(f"")
    out = "\n".join(lines)
    return out[:3900] + "..." if len(out) > 3900 else out


def bot_link(bot_name: str = "", bot_username: str = "") -> str:
    uname = (bot_username or "").strip().lstrip("@")
    name = (bot_name or "").strip() or (f"@{uname}" if uname else "Giveaway Bot")
    safe_name = html.escape(name)
    if uname:
        return f'<a href="https://t.me/{uname}">{safe_name}</a>'
    return safe_name


def render_owner_text(
    poll: dict[str, Any] | None,
    live_polls: list[dict[str, Any]],
    bot_name: str = "",
    bot_username: str = "",
) -> str:
    header = (
        f"✨ <b>ᴡᴇʟᴄᴏᴍᴇ ᴛᴏ {bot_link(bot_name, bot_username)}</b> ✨\n"
        "━━━━━━━━━━━━━━━━━━━━━━"
    )
    parts = [header]
    if live_polls:
        lines = ["🟢 <b>ʟɪᴠᴇ ᴠᴏᴛᴇꜱ :</b>"]
        for p in live_polls[:6]:
            cands = sorted(p.get("candidates", []), key=lambda x: (-int(x.get("votes", 0)), int(x["slot"])))
            total = sum(int(c.get("votes", 0)) for c in cands)
            summary = " • ".join(f"{html.escape(c['name'])}: {int(c.get('votes', 0))}" for c in cands[:3])
            lines.append(f"• <b>{html.escape(p['title'])}</b> — <b>{total}</b>")
            if summary:
                lines.append(f"  └ {summary}")
        if len(live_polls) > 6:
            lines.append(f"<i>+{len(live_polls) - 6} ᴀᴜʀ ʟɪᴠᴇ...</i>")
        parts.append("<blockquote>" + "\n".join(lines) + "</blockquote>")

    if poll and poll.get("status") == "draft":
        cands = poll.get("candidates", [])
        btn_disp = str(len(cands)) if cands else "ᴀᴜᴛᴏ (ᴠᴏᴛᴇ)"
        parts.append(
            f"📝 <b>ᴅʀᴀꜰᴛ :</b> {html.escape(poll['title'])}  •  "
            f"🔘 <b>ʙᴜᴛᴛᴏɴ :</b> {btn_disp}"
        )
    elif not live_polls:
        parts.append("<blockquote>📌 <b>ꜱᴛᴀᴛᴜꜱ :</b> ᴋᴏɪ ʟɪᴠᴇ ᴠᴏᴛɪɴɢ ɴᴀʜɪ ᴄʜᴀʟ ʀᴀʜɪ ʜᴀɪ</blockquote>")

    parts.append(promoted_line())
    return "\n".join(parts)


def render_owner_keyboard(is_owner_user: bool = False) -> dict[str, Any]:
    rows = [
        [make_btn("➕  ᴀᴅᴅ ɴᴇᴡ ᴘᴏʟʟ", "m:new", style="success")],
        [make_btn("🗳  ᴠᴏᴛᴇ ʙᴜᴛᴛᴏɴ ɴᴀᴍᴇ", "m:addc", style="success")],
        [make_btn("🚀  ꜱᴇɴᴅ ᴘᴏꜱᴛ ᴛᴏ ᴄʜᴀɴɴᴇʟ / ɢʀᴏᴜᴘ", "m:send", style="success")],
        [
            make_btn("⏹  ꜱᴛᴏᴘ ᴠᴏᴛᴇ", "m:stop", style="danger"),
            make_btn("🗑  ᴅᴇʟᴇᴛᴇ ᴘᴏꜱᴛ", "m:delpost", style="danger"),
        ],
        [
            make_btn("📢  ᴀᴅᴅ ᴄʜᴀɴɴᴇʟ / ɢʀᴏᴜᴘ", "m:chats", style="primary"),
            make_btn("😀  ʙᴜᴛᴛᴏɴ ᴇᴍᴏᴊɪ", "m:emoji", style="primary"),
        ],
        [
            make_btn("📊  ʟɪᴠᴇ ᴠᴏᴛᴇꜱ", "m:live", style="primary"),
            make_btn("❓  ʜᴏᴡ ᴛᴏ ᴜꜱᴇ", "m:help", style="primary"),
        ],
    ]
    if is_owner_user:
        rows.append([make_btn("👑  ᴏᴡɴᴇʀ ᴄᴏɴᴛʀᴏʟ", "oc:home", style="danger")])
    return {"inline_keyboard": rows}


def render_fj_prompt(title: str, link: str, extra_note: str = "") -> tuple[str, dict[str, Any]]:
    safe_title = html.escape(title or "Official Channel")
    lines = [
        "🔒 <b>ᴊᴏɪɴ ʀᴇǫᴜɪʀᴇᴅ</b>",
        "━━━━━━━━━━━━━━━━━━━━━━",
        f"<blockquote>ʙᴏᴛ ᴜꜱᴇ ᴋᴀʀɴᴇ ᴋᴇ ʟɪʏᴇ ᴘᴇʜʟᴇ <b>{safe_title}</b> ᴊᴏɪɴ / ʀᴇǫᴜᴇꜱᴛ ᴋᴀʀᴏ, ᴘʜɪʀ <b>ᴠᴇʀɪꜰʏ</b> ᴅᴀʙᴀᴏ.</blockquote>",
    ]
    if extra_note:
        lines.append(f"<i>{html.escape(extra_note)}</i>")
    rows: list[list[dict[str, Any]]] = []
    if link:
        rows.append([make_btn("🔗  ᴊᴏɪɴ / ʀᴇǫᴜᴇꜱᴛ", url=link, style="primary")])
    rows.append([make_btn("✅  ᴊᴏɪɴᴇᴅ / ᴠᴇʀɪꜰʏ", "fj:check", style="success")])
    return "\n".join(lines), {"inline_keyboard": rows}


def render_oc_stats_text(stats: dict[str, int]) -> str:
    return (
        "📊 <b>ᴀʟʟ ᴜꜱᴇʀꜱ & ᴀᴅᴍɪɴ ꜱᴛᴀᴛꜱ</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "<blockquote>"
        f"👥 <b>ᴛᴏᴛᴀʟ ᴜꜱᴇʀꜱ :</b> {stats['total_users']} (ʙʟᴏᴄᴋᴇᴅ: {stats['blocked_users']})\n"
        f"📢 <b>ʙᴏᴛ ᴀᴅᴍɪɴ ᴄʜᴀɴɴᴇʟꜱ :</b> {stats['total_channels']}\n"
        f"🏘 <b>ʙᴏᴛ ᴀᴅᴍɪɴ ɢʀᴏᴜᴘꜱ :</b> {stats['total_groups']}\n"
        f"🗳 <b>ᴛᴏᴛᴀʟ ᴘᴏʟʟꜱ :</b> {stats['total_polls']}\n"
        f"   ├ 🟢 ʟɪᴠᴇ : {stats['live_polls']}\n"
        f"   ├ ⏹ ꜱᴛᴏᴘᴘᴇᴅ : {stats['ended_polls']}\n"
        f"   └ 📝 ᴅʀᴀꜰᴛ : {stats['draft_polls']}\n"
        f"🔥 <b>ᴛᴏᴛᴀʟ ᴠᴏᴛᴇꜱ :</b> {stats['total_votes']}"
        "</blockquote>"
    )


def render_oc_home_text(gcfg: dict[str, Any], stats: dict[str, int], pending_reqs: int = 0) -> str:
    fj_on = bool(gcfg.get("bot_fj_enabled", False) and gcfg.get("bot_fj_chat_id"))
    fj_title = gcfg.get("bot_fj_title") or ""
    fj_user = gcfg.get("bot_fj_username") or ""
    fj_link = gcfg.get("bot_fj_link") or (f"https://t.me/{fj_user}" if fj_user else "")
    fj_disp = f"{fj_title} ({gcfg.get('bot_fj_chat_id')})" if gcfg.get("bot_fj_chat_id") else "ɴᴏᴛ ꜱᴇᴛ"

    log_on = bool(gcfg.get("log_enabled", False) and gcfg.get("log_chat_id"))
    log_disp = (
        f"{gcfg.get('log_chat_title') or 'Log Group'} ({gcfg.get('log_chat_id')})"
        if gcfg.get("log_chat_id")
        else "ɴᴏᴛ ꜱᴇᴛ"
    )
    return (
        "👑 <b>ᴏᴡɴᴇʀ ᴄᴏɴᴛʀᴏʟ ᴘᴀɴᴇʟ</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "<blockquote>"
        f"👥 <b>ᴜꜱᴇʀꜱ :</b> {stats['total_users']}  •  🟢 <b>ʟɪᴠᴇ ᴘᴏʟʟꜱ :</b> {stats['live_polls']}\n"
        f"📢 <b>ᴄʜᴀɴɴᴇʟꜱ :</b> {stats['total_channels']}  •  🏘 <b>ɢʀᴏᴜᴘꜱ :</b> {stats['total_groups']}"
        "</blockquote>\n"
        f"🔒 <b>ꜰᴏʀᴄᴇ ᴊᴏɪɴ :</b> {'🟢 ᴏɴ' if fj_on else '🔴 ᴏꜰꜰ'}\n"
        f"  ├ ᴄʜᴀᴛ : <code>{html.escape(fj_disp)}</code>\n"
        f"  ├ ʟɪɴᴋ : <code>{html.escape(fj_link or 'ɴᴏᴛ ꜱᴇᴛ')}</code>\n"
        f"  └ ᴘᴇɴᴅɪɴɢ ʀᴇǫꜱ : <b>{int(pending_reqs)}</b>\n"
        f"📋 <b>ʟᴏɢ ɢʀᴏᴜᴘ :</b> {'🟢 ᴏɴ' if log_on else '🔴 ᴏꜰꜰ'}\n"
        f"  └ ᴄʜᴀᴛ : <code>{html.escape(log_disp)}</code>"
    )


def render_oc_home_keyboard(
    fj_active: bool,
    log_active: bool,
    ch_count: int = 0,
    gr_count: int = 0,
) -> dict[str, Any]:
    toggle_label = "🔴 ꜰᴊ: ᴛᴜʀɴ ᴏꜰꜰ" if fj_active else "🟢 ꜰᴊ: ᴛᴜʀɴ ᴏɴ"
    log_label = "📋 ʟᴏɢ ɢʀᴏᴜᴘ (ᴏɴ)" if log_active else "📋 ʟᴏɢ ɢʀᴏᴜᴘ (ᴏꜰꜰ)"
    return {
        "inline_keyboard": [
            [make_btn("📊  ᴀʟʟ ᴜꜱᴇʀꜱ & ᴀᴅᴍɪɴ ꜱᴛᴀᴛꜱ", "oc:stats", style="primary")],
            [
                make_btn(f"📢  ᴄʜᴀɴɴᴇʟꜱ ({ch_count})", "oc:chans:0", style="success"),
                make_btn(f"🏘  ɢʀᴏᴜᴘꜱ ({gr_count})", "oc:groups:0", style="primary"),
            ],
            [
                make_btn("📢  ʙʀᴏᴀᴅᴄᴀꜱᴛ", "oc:bc", style="success"),
                make_btn(log_label, "oc:log", style="success" if log_active else "primary"),
            ],
            [
                make_btn("🔒  ꜱᴇᴛ ꜰᴊ ᴄʜᴀᴛ", "ofj:chat", style="primary"),
                make_btn("🔗  ꜱᴇᴛ ꜰᴊ ʟɪɴᴋ", "ofj:link", style="primary"),
            ],
            [
                make_btn(toggle_label, "ofj:toggle", style="danger" if fj_active else "success"),
                make_btn("🗑  ᴄʟᴇᴀʀ ꜰᴊ", "ofj:clear", style="danger"),
            ],
            [make_btn("🔄  ᴄʟᴇᴀʀ ᴘᴇɴᴅɪɴɢ ʀᴇǫꜱ", "ofj:clrreq", style="primary")],
            [make_btn("⬅️  ʙᴀᴄᴋ ᴛᴏ ᴘᴀɴᴇʟ", "m:home", style="primary")],
        ]
    }


def render_oc_log_text(gcfg: dict[str, Any]) -> str:
    log_cid = gcfg.get("log_chat_id")
    log_on = bool(gcfg.get("log_enabled", False) and log_cid)
    log_title = gcfg.get("log_chat_title") or "ɴᴏᴛ ꜱᴇᴛ"
    log_user = f"@{gcfg['log_chat_username']}" if gcfg.get("log_chat_username") else "Private"
    return (
        "📋 <b>ʟᴏɢ ɢʀᴏᴜᴘ ꜱᴇᴛᴛɪɴɢꜱ</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "<blockquote>"
        f"• ꜱᴛᴀᴛᴜꜱ : <b>{'🟢 ᴏɴ' if log_on else '🔴 ᴏꜰꜰ'}</b>\n"
        f"• ɢʀᴏᴜᴘ : <b>{html.escape(log_title)}</b>\n"
        f"• ɪᴅ : <code>{log_cid or 'ɴᴏᴛ ꜱᴇᴛ'}</code>\n"
        f"• ᴛʏᴘᴇ : {html.escape(log_user)}"
        "</blockquote>\n"
        "<i>ʏᴀʜᴀɴ ɴᴇᴡ ꜱᴛᴀʀᴛ, ᴀᴅᴍɪɴ ᴀᴅᴅ/ʀᴇᴍᴏᴠᴇ, ᴀᴜʀ ꜱᴀʀᴇ ɢɪᴠᴇᴀᴡᴀʏ ʟᴏɢꜱ ᴀᴀʏᴇɴɢᴇ.</i>"
    )


def render_oc_log_keyboard(log_active: bool) -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [make_btn("➕  ꜱᴇᴛ ʟᴏɢ ɢʀᴏᴜᴘ ɪᴅ", "olg:set", style="success")],
            [
                make_btn("🔴 ᴛᴜʀɴ ᴏꜰꜰ" if log_active else "🟢 ᴛᴜʀɴ ᴏɴ", "olg:toggle", style="danger" if log_active else "success"),
                make_btn("🔔 ꜱᴇɴᴅ ᴛᴇꜱᴛ", "olg:test", style="primary"),
            ],
            [make_btn("🗑  ᴄʟᴇᴀʀ ʟᴏɢ ɢʀᴏᴜᴘ", "olg:clear", style="danger")],
            [make_btn("⬅️  ᴏᴡɴᴇʀ ᴄᴏɴᴛʀᴏʟ", "oc:home", style="primary")],
        ]
    }


def render_bc_progress_text(
    target: str,
    done: int,
    total: int,
    u_ok: int,
    u_blk: int,
    u_fail: int,
    c_ok: int,
    c_dead: int,
    c_fail: int,
    g_ok: int,
    g_dead: int,
    g_fail: int,
    failed_chats: list[dict[str, Any]],
    cancelled: bool = False,
    finished: bool = False,
) -> str:
    label_map = {
        "users": "ᴜꜱᴇʀꜱ ʙʀᴏᴀᴅᴄᴀꜱᴛ",
        "channels": "ᴄʜᴀɴɴᴇʟꜱ ʙʀᴏᴀᴅᴄᴀꜱᴛ",
        "groups": "ɢʀᴏᴜᴘꜱ ʙʀᴏᴀᴅᴄᴀꜱᴛ",
        "all": "ʙʀᴏᴀᴅᴄᴀꜱᴛ (ᴀʟʟ)",
    }
    tlabel = label_map.get(target, "ʙʀᴏᴀᴅᴄᴀꜱᴛ")
    if finished:
        head = f"🛑 <b>{tlabel} ᴄᴀɴᴄᴇʟʟᴇᴅ</b>" if cancelled else f"✅ <b>{tlabel} ᴄᴏᴍᴘʟᴇᴛᴇ</b>"
    else:
        head = f"⏳ <b>ʟɪᴠᴇ {tlabel}...</b>"

    pct = int((done / total) * 100) if total > 0 else 100
    lines = [
        head,
        "━━━━━━━━━━━━━━━━━━━━━━",
        f"<blockquote>📊 <b>ᴘʀᴏɢʀᴇꜱꜱ :</b> {done}/{total} ({pct}%)</blockquote>",
    ]
    if target in ("users", "all"):
        lines.append(f"👥 <b>ᴜꜱᴇʀꜱ :</b> ✅ {u_ok}  •  🚫 {u_blk}  •  ❌ {u_fail}")
    if target in ("channels", "all"):
        lines.append(f"📢 <b>ᴄʜᴀɴɴᴇʟꜱ :</b> ✅ {c_ok}  •  💀 {c_dead}  •  ❌ {c_fail}")
    if target in ("groups", "all"):
        lines.append(f"🏘 <b>ɢʀᴏᴜᴘꜱ :</b> ✅ {g_ok}  •  💀 {g_dead}  •  ❌ {g_fail}")

    if failed_chats and target != "users":
        limit = 10 if finished else 6
        lines.append(f"\n<b>❌ ꜰᴀɪʟᴇᴅ ({len(failed_chats)}):</b>")
        shown = failed_chats[-limit:] if not finished else failed_chats[:limit]
        for fc in shown:
            k_icon = "🏘" if fc.get("kind") == "group" else "📢"
            s_icon = "💀" if fc.get("dead") else "❌"
            lines.append(
                f"  {s_icon}{k_icon} <b>{html.escape(fc['title'][:22])}</b> "
                f"(<code>{html.escape(fc['ref'])}</code>) — <i>{html.escape(fc['reason'])}</i>"
            )
        if len(failed_chats) > limit:
            lines.append(f"  <i>+{len(failed_chats) - limit} ᴀᴜʀ ꜰᴀɪʟᴇᴅ...</i>")

    lines.append(f"")
    out = "\n".join(lines)
    return out[:3900] + "..." if len(out) > 3900 else out


def render_help_text() -> str:
    return (
        "❓ <b>ʜᴏᴡ ᴛᴏ ᴜꜱᴇ</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "<blockquote>"
        "1️⃣ ʙᴏᴛ ᴋᴏ ᴀᴘɴᴇ ᴄʜᴀɴɴᴇʟ ʏᴀ ɢʀᴏᴜᴘ ᴍᴇɪɴ <b>ᴀᴅᴍɪɴ</b> ʙᴀɴᴀᴏ (ᴘᴏꜱᴛ, ᴇᴅɪᴛ, ᴅᴇʟᴇᴛᴇ).\n"
        "2️⃣ <b>ᴀᴅᴅ ᴄʜᴀɴɴᴇʟ / ɢʀᴏᴜᴘ</b> ᴍᴇɪɴ <code>@username</code>, <code>-100...</code> ɪᴅ ʏᴀ ꜰᴏʀᴡᴀʀᴅ ʙʜᴇᴊᴏ.\n"
        "3️⃣ <b>ᴀᴅᴅ ɴᴇᴡ ᴘᴏʟʟ</b> ꜱᴇ ɢɪᴠᴇᴀᴡᴀʏ ᴛɪᴛʟᴇ ʙᴀɴᴀᴏ.\n"
        "4️⃣ <b>ᴠᴏᴛᴇ ʙᴜᴛᴛᴏɴ ɴᴀᴍᴇ</b> ꜱᴇ ʙᴜᴛᴛᴏɴ ɴᴀᴀᴍ ʀᴀᴋʜᴏ (ʏᴀ ᴋʜᴀᴀʟɪ ᴄʜʜᴏᴅᴏ — ᴀᴜᴛᴏ <code>Vote</code> ʙᴀɴᴇɢᴀ).\n"
        "5️⃣ <b>ꜱᴇɴᴅ ᴘᴏꜱᴛ</b> ᴅᴀʙᴀᴋᴀʀ ᴄʜᴀɴɴᴇʟ ʏᴀ ɢʀᴏᴜᴘ ᴍᴇɪɴ ʟɪᴠᴇ ᴋᴀʀᴏ.\n"
        "6️⃣ <b>ʟɪᴠᴇ ᴠᴏᴛᴇꜱ</b>, <b>ꜱᴛᴏᴘ ᴠᴏᴛᴇ</b>, ᴀᴜʀ <b>ᴅᴇʟᴇᴛᴇ ᴘᴏꜱᴛ</b> ꜱᴇ ꜱᴀʙ ᴄᴏɴᴛʀᴏʟ ᴋᴀʀᴏ."
        "</blockquote>"
    )

# --- WINNER KEEP BUTTONS START ---
_orig_render_poll_text = render_poll_text
_orig_render_poll_keyboard = render_poll_keyboard


def _rank_label(n: int) -> str:
    if 10 <= (n % 100) <= 20:
        suf = "ᴛʜ"
    else:
        suf = {1: "ꜱᴛ", 2: "ɴᴅ", 3: "ʀᴅ"}.get(n % 10, "ᴛʜ")
    return f"{n}{suf}"


def _link_name(name: str, url: str = "") -> str:
    safe = html.escape(name)
    if url:
        return f'<a href="{html.escape(url, quote=True)}">{safe}</a>'
    return safe


def contestant_display_name(poll: dict[str, Any]) -> str:
    title = str(poll.get("title") or "").strip()
    cands = poll.get("candidates") or []
    if len(cands) == 1:
        cname = str(cands[0].get("name") or "").strip()
        if not cname or cname.lower() in ("vote", "vote here", "vote now", "voting"):
            return title or "Participant"
        if title and title.lower() not in ("giveaway", "poll", "vote", "voting"):
            return title
        return cname or title or "Participant"
    return title or "Participant"


def render_poll_text(poll: dict[str, Any]) -> str:
    if poll.get("status") != "ended":
        return _orig_render_poll_text(poll)
    title = html.escape(str(poll.get("title") or "Giveaway")[:120])
    if poll.get("is_winner") is False:
        rank_lbl = html.escape(str(poll.get("rank_label") or "Closed"))
        return (
            f"<b>{title}</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<blockquote>⏹ <b>ᴠᴏᴛɪɴɢ ꜱᴛᴏᴘᴘᴇᴅ</b> • {rank_lbl}</blockquote>"
        )
    wtext = html.escape(str(poll.get("winner_text") or "No votes"))
    return (
        f"<b>{title}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        f"<blockquote>⏹ <b>ᴠᴏᴛɪɴɢ ꜱᴛᴏᴘᴘᴇᴅ</b> • 🏆 <b>{wtext}</b></blockquote>"
    )


def render_poll_keyboard(poll: dict[str, Any], *args: Any, **kwargs: Any) -> dict[str, Any]:
    if poll.get("status") == "ended":
        tmp = dict(poll)
        tmp["status"] = "live"
        return _orig_render_poll_keyboard(tmp, *args, **kwargs)
    return _orig_render_poll_keyboard(poll, *args, **kwargs)


def render_winner_post_text(poll: dict[str, Any], winner_url: str = "") -> str:
    title = html.escape(str(poll.get("title") or "Giveaway")[:120])
    cands = sorted(
        poll.get("candidates", []),
        key=lambda x: (-int(x.get("votes", 0)), int(x.get("slot", 0))),
    )
    total = sum(int(c.get("votes", 0)) for c in cands)
    top = int(cands[0].get("votes", 0)) if cands else 0
    winners = [c for c in cands if top > 0 and int(c.get("votes", 0)) == top]

    if len(cands) == 1:
        dname = contestant_display_name(poll)[:40]
        if top > 0:
            w_disp = _link_name(dname, winner_url)
            return (
                "🎉 <b>ɢɪᴠᴇᴀᴡᴀʏ ᴡɪɴɴᴇʀ</b> 🎉\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🏆 <b>ᴡɪɴɴᴇʀ :</b> {w_disp}\n"
                f"🗳 <b>ᴠᴏᴛᴇꜱ :</b> {top}"
            )
        return (
            "🎉 <b>ɢɪᴠᴇᴀᴡᴀʏ ʀᴇꜱᴜʟᴛ</b> 🎉\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📌 <b>{html.escape(dname)}</b>\n"
            "ℹ️ <b>ᴋᴏɪ ᴠᴏᴛᴇ ɴᴀʜɪ ᴀᴀʏᴀ</b>\n"
            "🗳 <b>ᴠᴏᴛᴇꜱ :</b> 0"
        )

    if winners:
        shown = [_link_name(str(w.get("name") or "Participant")[:40], winner_url) for w in winners[:5]]
        wnames = " &amp; ".join(shown)
        if len(winners) > 5:
            wnames += f" +{len(winners) - 5}"
        lbl = "ᴡɪɴɴᴇʀ" if len(winners) == 1 else "ᴡɪɴɴᴇʀꜱ (ᴛɪᴇ)"
        head_tag = "ɢɪᴠᴇᴀᴡᴀʏ ᴡɪɴɴᴇʀ"
        win_line = f"🏆 <b>{lbl} :</b> {wnames}"
    else:
        head_tag = "ɢɪᴠᴇᴀᴡᴀʏ ʀᴇꜱᴜʟᴛ"
        win_line = "ℹ️ <b>ᴋᴏɪ ᴠᴏᴛᴇ ɴᴀʜɪ ᴀᴀʏᴀ</b>"

    lines: list[str] = []
    used = 0
    tier = 0
    prev_v: int | None = None
    for i, c in enumerate(cands, 1):
        v = int(c.get("votes", 0))
        if prev_v is None or v < prev_v:
            tier += 1
        prev_v = v
        cname = html.escape(str(c.get("name") or "Participant")[:35])
        pct = f" ({(v * 100) // total}%)" if total > 0 else ""
        if top > 0:
            badge = "🥇" if v == top else ("🥈" if tier == 2 else ("🥉" if tier == 3 else "▫️"))
            row = f"{badge} <b>{_rank_label(tier)} :</b> {cname} — <b>{v}</b>{pct}"
        else:
            row = f"{i}. {cname} — <b>0</b>"
        if lines and used + len(row) > 650:
            lines.append(f"<i>+{len(cands) - (i - 1)} ᴀᴜʀ ɴᴀᴀᴍ...</i>")
            break
        lines.append(row)
        used += len(row) + 1

    body = ("\n<blockquote>" + "\n".join(lines) + "</blockquote>") if lines else ""
    return (
        f"🎉 <b>{head_tag}</b> 🎉\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📌 <b>{title}</b>\n\n"
        f"{win_line}"
        f"{body}\n"
        f"🗳 <b>ᴛᴏᴛᴀʟ ᴠᴏᴛᴇꜱ :</b> {total}"
    )


def render_group_winner_post_text(entries: list[dict[str, Any]], chat_title: str = "") -> str:
    sorted_e = sorted(entries, key=lambda x: (-int(x["votes"]), str(x["name"]).lower()))
    total = sum(int(e["votes"]) for e in sorted_e)
    top = int(sorted_e[0]["votes"]) if sorted_e else 0
    winners = [e for e in sorted_e if top > 0 and int(e["votes"]) == top]

    if winners:
        shown = [_link_name(str(w["name"])[:40], str(w.get("url") or "")) for w in winners[:5]]
        wnames = " &amp; ".join(shown)
        if len(winners) > 5:
            wnames += f" +{len(winners) - 5}"
        lbl = "ᴡɪɴɴᴇʀ" if len(winners) == 1 else "ᴡɪɴɴᴇʀꜱ (ᴛɪᴇ)"
        head_tag = "ɢɪᴠᴇᴀᴡᴀʏ ᴡɪɴɴᴇʀ"
        win_line = f"🏆 <b>{lbl} :</b> {wnames}"
    else:
        head_tag = "ɢɪᴠᴇᴀᴡᴀʏ ʀᴇꜱᴜʟᴛ"
        win_line = "ℹ️ <b>ᴋᴏɪ ᴠᴏᴛᴇ ɴᴀʜɪ ᴀᴀʏᴀ</b>"

    lines: list[str] = []
    used = 0
    tier = 0
    prev_v: int | None = None
    for i, e in enumerate(sorted_e, 1):
        v = int(e["votes"])
        if prev_v is None or v < prev_v:
            tier += 1
        prev_v = v
        nm = _link_name(str(e["name"])[:35], str(e.get("url") or ""))
        pct = f" ({(v * 100) // total}%)" if total > 0 else ""
        if top > 0:
            badge = "🥇" if v == top else ("🥈" if tier == 2 else ("🥉" if tier == 3 else "▫️"))
            row = f"{badge} <b>{_rank_label(tier)} :</b> {nm} — <b>{v}</b>{pct}"
        else:
            row = f"{i}. {nm} — <b>0</b>"
        if lines and used + len(row) > 700:
            lines.append(f"<i>+{len(sorted_e) - (i - 1)} ᴀᴜʀ ɴᴀᴀᴍ...</i>")
            break
        lines.append(row)
        used += len(row) + 1

    head_sub = f"\n📢 <b>{html.escape(chat_title[:60])}</b>\n" if chat_title else "\n"
    body = ("\n<blockquote>" + "\n".join(lines) + "</blockquote>") if lines else ""
    return (
        f"🎉 <b>{head_tag}</b> 🎉\n"
        "━━━━━━━━━━━━━━━━━━━━━━"
        f"{head_sub}\n"
        f"{win_line}"
        f"{body}\n"
        f"🗳 <b>ᴛᴏᴛᴀʟ ᴠᴏᴛᴇꜱ :</b> {total}"
    )
# --- WINNER KEEP BUTTONS END ---
