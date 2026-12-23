import html
from typing import Any

_OLD_DEFAULT_DESC = "Neeche green button dabakar apne favourite naam ko vote do."
_SMALL_CAPS_MAP = str.maketrans(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢ",
)


def fmt_text(text: str, fancy: bool) -> str:
    return text.translate(_SMALL_CAPS_MAP) if fancy else text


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


def render_poll_text(poll: dict[str, Any]) -> str:
    fancy = bool(poll.get("fancy_font", False))
    title = html.escape(fmt_text(poll.get("title", "Vote"), fancy))
    desc_raw = (poll.get("description") or "").strip()
    desc = "" if desc_raw == _OLD_DEFAULT_DESC else html.escape(desc_raw)
    lines = [f"<b>{title}</b>"]
    if desc:
        lines.append(desc)
    if poll.get("status") == "ended":
        w = html.escape(poll.get("winner_text") or "No votes")
        lines.append(f"🏆 Winner: <b>{w}</b>")
    out = "\n".join(lines)
    if poll.get("photo_file_id") and len(out) > 1000:
        out = out[:995] + "..."
    return out


def render_poll_keyboard(poll: dict[str, Any], vote_emoji_id: str = "") -> dict[str, Any]:
    poll_id = poll["_id"]
    fancy = bool(poll.get("fancy_font", False))
    show_counts = bool(poll.get("show_counts", True))
    layout = 2 if int(poll.get("layout", 1)) == 2 else 1
    status = poll.get("status", "draft")
    cands = sorted(poll.get("candidates", []), key=lambda x: x["slot"])

    top_votes, winners = compute_winners(cands)
    winner_slots = {w["slot"] for w in winners} if status == "ended" and top_votes > 0 else set()
    emoji_id = vote_emoji_id.strip() or None
    buttons: list[dict[str, Any]] = []

    for c in cands:
        slot = int(c["slot"])
        votes = int(c.get("votes", 0))
        name = fmt_text(c["name"], fancy)
        label = f"{name} • {votes}" if show_counts else name
        if status == "ended":
            is_win = slot in winner_slots
            if is_win:
                label = f"🏆 {label}"
            buttons.append(
                make_btn(
                    label,
                    callback_data=f"ended:{poll_id}",
                    style="success" if is_win else None,
                    emoji_id=emoji_id if is_win else None,
                )
            )
        else:
            buttons.append(
                make_btn(
                    label,
                    callback_data=f"v:{poll_id}:{slot}",
                    style="success",
                    emoji_id=emoji_id,
                )
            )

    rows = [buttons[i : i + layout] for i in range(0, len(buttons), layout)]
    return {"inline_keyboard": rows}


def render_owner_text(poll: dict[str, Any] | None, chat_count: int = 0, global_cfg: dict[str, Any] | None = None) -> str:
    if not poll:
        return "<b>Giveaway Panel</b>\nKoi active poll nahi hai."
    return f"<b>Giveaway Panel</b>\nActive: <b>{html.escape(poll['title'])}</b> ({poll['status'].upper()})"


def render_owner_keyboard() -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                make_btn("➕ Naya Poll", "m:new", style="success"),
                make_btn("👤 Add Naam", "m:addc", style="success"),
            ],
            [
                make_btn("🚀 Send Post", "m:send", style="success"),
                make_btn("🗑 Delete Post", "m:delpost", style="danger"),
            ],
            [
                make_btn("📢 Channels", "m:chats", style="primary"),
                make_btn("🏁 End Vote", "m:end", style="danger"),
            ],
            [
                make_btn("⚙️ Settings", "m:set", style="primary"),
                make_btn("👮 Admins", "m:admins", style="primary"),
            ],
        ]
    }


def render_settings_keyboard(poll: dict[str, Any]) -> dict[str, Any]:
    lay = "1/Row" if int(poll.get("layout", 1)) == 1 else "2/Row"
    fj = "ON" if poll.get("force_join", True) else "OFF"
    vc = "ON" if poll.get("allow_change", False) else "OFF"
    ar = "ON" if poll.get("auto_remove_leave", True) else "OFF"
    sc = "ON" if poll.get("show_counts", True) else "OFF"
    ff = "ON" if poll.get("fancy_font", False) else "OFF"
    return {
        "inline_keyboard": [
            [
                make_btn("📋 Switch Poll", "m:polls", style="primary"),
                make_btn("👁 Preview", "m:prev", style="primary"),
            ],
            [
                make_btn("📊 Result", "m:lb", style="primary"),
                make_btn("🔄 Refresh", "m:ref", style="success"),
            ],
            [
                make_btn("📌 Force Channel", "bs:fj", style="primary"),
                make_btn("😀 Vote Emoji", "bs:emoji", style="primary"),
            ],
            [
                make_btn(f"📐 Layout: {lay}", "tog:layout"),
                make_btn(f"🔢 Counts: {sc}", "tog:show_counts"),
            ],
            [
                make_btn(f"🔒 Force Join: {fj}", "tog:force_join", style="success" if fj == "ON" else None),
                make_btn(f"♻️ Change: {vc}", "tog:allow_change", style="success" if vc == "ON" else None),
            ],
            [
                make_btn(f"🚪 Leave Cut: {ar}", "tog:auto_remove_leave", style="success" if ar == "ON" else None),
                make_btn(f"✨ Font: {ff}", "tog:fancy_font", style="success" if ff == "ON" else None),
            ],
            [
                make_btn("✏️ Title", "st:title"),
                make_btn("📝 Note", "st:desc"),
                make_btn("🖼 Banner", "st:photo"),
            ],
            [
                make_btn("👥 List", "st:manage"),
                make_btn("🧹 Reset Votes", "st:resetask", style="danger"),
            ],
            [make_btn("⬅️ Back", "m:home", style="primary")],
        ]
    }
