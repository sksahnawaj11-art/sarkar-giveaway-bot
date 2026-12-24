import html
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))
TITLE_EMOJI = "✨"

TAGLINES = [
    "Vote for your favourite!",
    "Join & vote your favourite!",
    "Support your favourite • Vote now!",
    "Giveaway Vote • Cast your vote!",
    "Tap below & vote your favourite!",
]


def fmt_ist(ts: int) -> str:
    if not ts:
        return "N/A"
    return datetime.fromtimestamp(int(ts), tz=IST).strftime("%d %b %Y")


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
    count = max(6, min(22, round(width)))
    return "━" * count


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
            return (
                f"<b>{safe_title}</b>\n"
                f"{border}\n"
                f"<blockquote><i>Voting Stopped • 🏆 {wnames} ({top})</i></blockquote>"
            )
        return f"<b>{safe_title}</b>\n{border}\n<blockquote><i>Voting Stopped</i></blockquote>"

    tagline = html.escape(get_poll_tagline(poll))
    return f"<b>{safe_title}</b>\n{border}\n<blockquote><i>{tagline}</i></blockquote>"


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
            rows.append(
                [make_btn(label, callback_data=f"ended:{poll_id}", style="success" if is_win else None)]
            )
        else:
            label = f"{c['name']} • {votes}"
            if not eid and etext:
                label = f"{etext} {label}"
            rows.append(
                [make_btn(label, callback_data=f"v:{poll_id}:{slot}", style="success", emoji_id=eid)]
            )
    return {"inline_keyboard": rows}


def render_live_text(live_polls: list[dict[str, Any]]) -> str:
    if not live_polls:
        return "<b>📊 Live Votes</b>\n━━━━━━━━━━━━━━━━━━━━━━\nAbhi aapki koi live voting nahi chal rahi hai."
    lines = ["<b>📊 Live Running Votes</b>", "━━━━━━━━━━━━━━━━━━━━━━"]
    for p in live_polls[:12]:
        cands = sorted(p.get("candidates", []), key=lambda x: (-int(x.get("votes", 0)), int(x["slot"])))
        total = sum(int(c.get("votes", 0)) for c in cands)
        lines.append(f"\n🟢 <b>{html.escape(p['title'])}</b> — <b>{total}</b> votes")
        for c in cands[:8]:
            lines.append(f"  • {html.escape(c['name'])}: <b>{int(c.get('votes', 0))}</b>")
    if len(live_polls) > 12:
        lines.append(f"\n<i>+{len(live_polls) - 12} aur live polls</i>")
    out = "\n".join(lines)
    return out[:3900] + "..." if len(out) > 3900 else out


def render_owner_text(poll: dict[str, Any] | None, live_polls: list[dict[str, Any]]) -> str:
    header = (
        "✨ <b>ᴡᴇʟᴄᴏᴍᴇ ᴛᴏ ɢɪᴠᴇᴀᴡᴀʏ ᴘᴏꜱᴛ ʙᴏᴛ</b> ✨\n"
        "━━━━━━━━━━━━━━━━━━━━━━"
    )
    parts = [header]
    if live_polls:
        lines = ["🟢 <b>ᴍᴇʀᴇ ʟɪᴠᴇ ᴠᴏᴛᴇꜱ :</b>"]
        for p in live_polls[:4]:
            cands = sorted(p.get("candidates", []), key=lambda x: (-int(x.get("votes", 0)), int(x["slot"])))
            total = sum(int(c.get("votes", 0)) for c in cands)
            summary = " • ".join(f"{html.escape(c['name'])}: {int(c.get('votes', 0))}" for c in cands[:3])
            lines.append(f"• <b>{html.escape(p['title'])}</b> — <b>{total}</b>")
            if summary:
                lines.append(f"  └ {summary}")
        if len(live_polls) > 4:
            lines.append(f"<i>+{len(live_polls) - 4} aur live...</i>")
        parts.append("<blockquote>" + "\n".join(lines) + "</blockquote>")
    elif not poll:
        parts.append("<blockquote>📌 <b>ꜱᴛᴀᴛᴜꜱ :</b> ᴋᴏɪ ᴀᴄᴛɪᴠᴇ ᴘᴏʟʟ ɴᴀʜɪ ʜᴀɪ</blockquote>")

    if poll:
        cands = poll.get("candidates", [])
        total = sum(int(c.get("votes", 0)) for c in cands)
        parts.append(
            f"📌 <b>ᴀᴄᴛɪᴠᴇ :</b> {html.escape(poll['title'])}  •  "
            f"👥 <b>ɴᴀᴀᴍ :</b> {len(cands)}  •  🗳 <b>ᴠᴏᴛᴇꜱ :</b> {total}"
        )
    parts.append("<i>🔒 ᴘʀɪᴠᴀᴛᴇ ᴡᴏʀᴋꜱᴘᴀᴄᴇ • ꜰᴏʀᴄᴇ ᴊᴏɪɴ ᴏɴ</i>")
    return "\n".join(parts)


def render_owner_keyboard(is_owner_user: bool = False) -> dict[str, Any]:
    rows = [
        [make_btn("➕  Add New Poll", "m:new", style="success")],
        [make_btn("👤  Add / Edit Naam", "m:addc", style="success")],
        [make_btn("🚀  Send Post to Channel", "m:send", style="success")],
        [
            make_btn("⏹  Stop Vote", "m:stop", style="danger"),
            make_btn("🗑  Delete Post", "m:delpost", style="danger"),
        ],
        [
            make_btn("📢  Add Chat ID", "m:chats", style="primary"),
            make_btn("😀  Button Emoji", "m:emoji", style="primary"),
        ],
        [make_btn("📊  Live Votes", "m:live", style="primary")],
    ]
    if is_owner_user:
        rows.append([make_btn("👑  Owner Control", "oc:home", style="danger")])
    return {"inline_keyboard": rows}


def render_fj_prompt(title: str, link: str, extra_note: str = "") -> tuple[str, dict[str, Any]]:
    safe_title = html.escape(title or "Official Channel")
    lines = [
        "🔒 <b>ᴊᴏɪɴ ʀᴇǫᴜɪʀᴇᴅ</b>",
        "━━━━━━━━━━━━━━━━━━━━━━",
        f"<blockquote>Bot use karne ke liye pehle <b>{safe_title}</b> join karo, phir neeche <b>Verify</b> dabao.</blockquote>",
    ]
    if extra_note:
        lines.append(f"<i>{html.escape(extra_note)}</i>")
    rows: list[list[dict[str, Any]]] = []
    if link:
        rows.append([make_btn("🔗  Join Channel", url=link, style="primary")])
    rows.append([make_btn("✅  Joined / Verify", "fj:check", style="success")])
    return "\n".join(lines), {"inline_keyboard": rows}


def render_oc_stats_text(stats: dict[str, int]) -> str:
    return (
        "📊 <b>All Users Stats</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "<blockquote>"
        f"👥 <b>Total Users :</b> {stats['total_users']} (Blocked: {stats['blocked_users']})\n"
        f"📢 <b>Active Channels :</b> {stats['total_channels']}\n"
        f"🗳 <b>Total Polls :</b> {stats['total_polls']}\n"
        f"   ├ 🟢 Live : {stats['live_polls']}\n"
        f"   ├ ⏹ Stopped : {stats['ended_polls']}\n"
        f"   └ 📝 Draft : {stats['draft_polls']}\n"
        f"🔥 <b>Total Votes Cast :</b> {stats['total_votes']}"
        "</blockquote>\n"
        "<i>Sirf aapko (Owner) hi sabka data dikhta hai.</i>"
    )


def render_oc_home_text(gcfg: dict[str, Any], stats: dict[str, int]) -> str:
    fj_on = bool(gcfg.get("bot_fj_enabled", False))
    fj_chat_id = gcfg.get("bot_fj_chat_id")
    fj_title = gcfg.get("bot_fj_title") or ""
    fj_user = gcfg.get("bot_fj_username") or ""
    fj_link = gcfg.get("bot_fj_link") or (f"https://t.me/{fj_user}" if fj_user else "")

    chat_disp = (
        f"{fj_title} ({fj_chat_id})"
        if fj_chat_id
        else "Not Set"
    )
    status_disp = "🟢 ON" if (fj_on and fj_chat_id) else "🔴 OFF"
    return (
        "👑 <b>Owner Control Panel</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "<blockquote>"
        f"👥 <b>Users :</b> {stats['total_users']}  •  "
        f"📢 <b>Channels :</b> {stats['total_channels']}  •  "
        f"🟢 <b>Live :</b> {stats['live_polls']}"
        "</blockquote>\n"
        "<b>Bot Start Force Join</b>\n"
        f"• Status : <b>{status_disp}</b>\n"
        f"• Chat : <code>{html.escape(chat_disp)}</code>\n"
        f"• Link : <code>{html.escape(fj_link or 'Not Set')}</code>"
    )


def render_oc_home_keyboard(fj_active: bool) -> dict[str, Any]:
    toggle_label = "🔴 FJ: Turn OFF" if fj_active else "🟢 FJ: Turn ON"
    return {
        "inline_keyboard": [
            [make_btn("📊  All Users Stats", "oc:stats", style="primary")],
            [make_btn("📢  Broadcast", "oc:bc", style="success")],
            [
                make_btn("🔒  Set FJ Chat", "ofj:chat", style="primary"),
                make_btn("🔗  Set FJ Link", "ofj:link", style="primary"),
            ],
            [
                make_btn(toggle_label, "ofj:toggle", style="danger" if fj_active else "success"),
                make_btn("🗑  Clear FJ", "ofj:clear", style="danger"),
            ],
            [make_btn("⬅️  Back to Panel", "m:home", style="primary")],
        ]
    }
