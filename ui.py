import html
from typing import Any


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


def render_poll_text(poll: dict[str, Any]) -> str:
    return f"<b>{html.escape(poll.get('title', 'Vote'))}</b>"


def render_poll_keyboard(
    poll: dict[str, Any],
    vote_emoji_id: str = "",
    vote_emoji_text: str = "",
) -> dict[str, Any]:
    poll_id = poll["_id"]
    cands = sorted(poll.get("candidates", []), key=lambda x: x["slot"])
    eid = vote_emoji_id.strip() or None
    etext = vote_emoji_text.strip()

    rows: list[list[dict[str, Any]]] = []
    for c in cands:
        slot = int(c["slot"])
        votes = int(c.get("votes", 0))
        label = f"{c['name']} • {votes}"
        if not eid and etext:
            label = f"{etext} {label}"
        rows.append(
            [
                make_btn(
                    label,
                    callback_data=f"v:{poll_id}:{slot}",
                    style="success",
                    emoji_id=eid,
                )
            ]
        )
    return {"inline_keyboard": rows}


def render_owner_text(poll: dict[str, Any] | None) -> str:
    header = (
        "✨ <b>ᴡᴇʟᴄᴏᴍᴇ ᴛᴏ ɢɪᴠᴇᴀᴡᴀʏ ᴘᴏꜱᴛ ʙᴏᴛ</b> ✨\n"
        "━━━━━━━━━━━━━━━━━━━━━━"
    )
    if not poll:
        return (
            f"{header}\n"
            "<blockquote>📌 <b>ꜱᴛᴀᴛᴜꜱ :</b> ᴋᴏɪ ᴀᴄᴛɪᴠᴇ ᴘᴏʟʟ ɴᴀʜɪ ʜᴀɪ\n"
            "👇 <b>ɴᴇᴇᴄʜᴇ ꜱᴇ ɴᴀʏᴀ ᴘᴏʟʟ ʙᴀɴᴀᴏ</b></blockquote>\n"
            "<i>ᴍᴀɴᴀɢᴇ ɢɪᴠᴇᴀᴡᴀʏ &amp; ᴠᴏᴛᴇ ᴘᴏꜱᴛꜱ ᴇᴀꜱɪʟʏ</i>"
        )
    cands = poll.get("candidates", [])
    total = sum(int(c.get("votes", 0)) for c in cands)
    title = html.escape(poll.get("title", "Vote"))
    return (
        f"{header}\n"
        f"<blockquote>📌 <b>ᴀᴄᴛɪᴠᴇ :</b> {title}\n"
        f"👥 <b>ɴᴀᴀᴍ :</b> {len(cands)}   •   🗳 <b>ᴠᴏᴛᴇꜱ :</b> {total}</blockquote>\n"
        "<i>ᴍᴀɴᴀɢᴇ ɢɪᴠᴇᴀᴡᴀʏ &amp; ᴠᴏᴛᴇ ᴘᴏꜱᴛꜱ ᴇᴀꜱɪʟʏ</i>"
    )


def render_owner_keyboard() -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [make_btn("➕  Add New Poll", "m:new", style="success")],
            [make_btn("👤  Add / Edit Naam", "m:addc", style="success")],
            [make_btn("🚀  Send Post to Channel", "m:send", style="success")],
            [make_btn("🗑  Delete Post", "m:delpost", style="danger")],
            [
                make_btn("📢  Add Chat ID", "m:chats", style="primary"),
                make_btn("😀  Button Emoji", "m:emoji", style="primary"),
            ],
            [
                make_btn("🔒  Force Join", "m:fj", style="primary"),
                make_btn("👮  Admins", "m:admins", style="primary"),
            ],
        ]
    }
