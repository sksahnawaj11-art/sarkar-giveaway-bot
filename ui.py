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
        rows.append([make_btn(label, callback_data=f"v:{poll_id}:{slot}", style="success", emoji_id=eid)])
    return {"inline_keyboard": rows}


def render_owner_text(poll: dict[str, Any] | None) -> str:
    if not poll:
        return "<b>Giveaway Panel</b>\nKoi poll active nahi hai."
    return f"<b>Giveaway Panel</b>\nActive: <b>{html.escape(poll['title'])}</b>"


def render_owner_keyboard() -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                make_btn("➕ Add Poll", "m:new", style="success"),
                make_btn("👤 Add Naam", "m:addc", style="success"),
            ],
            [
                make_btn("🚀 Send Post", "m:send", style="success"),
                make_btn("🗑 Delete Post", "m:delpost", style="danger"),
            ],
            [
                make_btn("📢 Add Chat ID", "m:chats", style="primary"),
                make_btn("😀 Emoji", "m:emoji", style="primary"),
            ],
            [
                make_btn("🔒 Force Join", "m:fj", style="primary"),
                make_btn("👮 Admins", "m:admins", style="primary"),
            ],
        ]
    }
