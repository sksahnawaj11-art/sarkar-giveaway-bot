import html
import unicodedata
from typing import Any

TITLE_EMOJI = "✨"

TAGLINES = [
    "Vote for your favourite!",
    "Join & vote your favourite!",
    "Support your favourite • Vote now!",
    "Giveaway Vote • Cast your vote!",
    "Tap below & vote your favourite!",
]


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
        return "<b>📊 Live Votes</b>\n━━━━━━━━━━━━━━━━━━━━━━\nAbhi koi live voting nahi chal rahi hai."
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
        lines = ["🟢 <b>ʟɪᴠᴇ ᴠᴏᴛᴇꜱ :</b>"]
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
    parts.append("<i>🔒 ꜰᴏʀᴄᴇ ᴊᴏɪɴ &amp; ʟᴇᴀᴠᴇ ᴄᴜᴛ : ᴏɴ</i>")
    return "\n".join(parts)


def render_owner_keyboard(show_admins: bool = True) -> dict[str, Any]:
    last_row = [make_btn("📊  Live Votes", "m:live", style="primary")]
    if show_admins:
        last_row.append(make_btn("👮  Admins", "m:admins", style="primary"))
    return {
        "inline_keyboard": [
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
            last_row,
        ]
    }
