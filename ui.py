import html
from typing import Any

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
    winners = [c for c in candidates if int(c.get("votes", 0)) == top]
    return top, winners


def render_poll_text(poll: dict[str, Any]) -> str:
    fancy = bool(poll.get("fancy_font", False))
    title = html.escape(fmt_text(poll.get("title", "Giveaway Vote"), fancy))
    desc = html.escape(poll.get("description", ""))
    cands = poll.get("candidates", [])
    total = sum(int(c.get("votes", 0)) for c in cands)
    status = poll.get("status", "draft")

    lines = [
        f"<b>{title}</b>",
        "──────────────────",
    ]
    if desc:
        lines.append(desc)
        lines.append("")

    if status == "ended":
        winner_text = html.escape(poll.get("winner_text") or "Koi vote nahi aaya")
        lines.append(f"<blockquote>🏆 Winner: <b>{winner_text}</b>\n🗳 Total Votes: <b>{total}</b>  •  Status: <b>ENDED</b></blockquote>")
    elif status == "live":
        lines.append(f"<blockquote>🗳 Total Votes: <b>{total}</b>  •  Status: <b>LIVE</b></blockquote>")
    else:
        lines.append(f"<blockquote>🗳 Total Votes: <b>{total}</b>  •  Status: <b>PREVIEW</b></blockquote>")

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
        label = f"{slot}. {name}"
        if show_counts:
            label = f"{label}  •  {votes}"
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


def render_owner_text(poll: dict[str, Any] | None, chat_count: int, global_cfg: dict[str, Any]) -> str:
    fj = html.escape(str(global_cfg.get("force_join_chat") or "Not Set"))
    em = html.escape(str(global_cfg.get("vote_emoji_id") or "None"))
    adm_cnt = len(global_cfg.get("admin_ids", []))
    if not poll:
        return (
            "<b>Sarkar Giveaway Panel</b>\n"
            "──────────────────\n"
            "Abhi koi poll active nahi hai.\n\n"
            f"Saved Chats: <b>{chat_count}</b>  •  Admins: <b>{adm_cnt}</b>\n"
            f"Force Channel: <code>{fj}</code>\n"
            f"Vote Emoji ID: <code>{em}</code>\n\n"
            "Shuru karne ke liye <b>Naya Poll</b> dabao."
        )
    cands = poll.get("candidates", [])
    total = sum(int(c.get("votes", 0)) for c in cands)
    pub_count = len(poll.get("published", []))
    return (
        "<b>Sarkar Giveaway Panel</b>\n"
        "──────────────────\n"
        f"Active Poll: <b>{html.escape(poll['title'])}</b>\n"
        f"Status: <b>{poll['status'].upper()}</b>  •  ID: <code>{poll['_id']}</code>\n"
        f"Participants: <b>{len(cands)}</b>  •  Total Votes: <b>{total}</b>\n"
        f"Saved Chats: <b>{chat_count}</b>  •  Posted In: <b>{pub_count}</b>\n"
        f"Force Channel: <code>{fj}</code>  •  Admins: <b>{adm_cnt}</b>\n"
        f"Vote Emoji ID: <code>{em}</code>"
    )


def render_owner_keyboard() -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                make_btn("➕ Naya Poll", "m:new", style="success"),
                make_btn("📋 Mere Polls", "m:polls", style="primary"),
            ],
            [
                make_btn("📢 Channels / Groups", "m:chats", style="primary"),
                make_btn("👤 Add Naam/Number", "m:addc", style="success"),
            ],
            [
                make_btn("👁 Preview Poll", "m:prev", style="primary"),
                make_btn("🚀 Send to Chat", "m:send", style="success"),
            ],
            [
                make_btn("⚙️ Poll Settings", "m:set", style="primary"),
                make_btn("📊 Leaderboard", "m:lb", style="primary"),
            ],
            [
                make_btn("🛠 Bot Settings", "m:botset", style="primary"),
                make_btn("👮 Admins", "m:admins", style="primary"),
            ],
            [
                make_btn("🔄 Refresh Live Post", "m:ref", style="primary"),
                make_btn("🏁 End Voting", "m:end", style="danger"),
            ],
        ]
    }


def render_bot_settings_keyboard() -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                make_btn("📌 Force Channel ID", "bs:fj", style="primary"),
                make_btn("😀 Vote Emoji ID", "bs:emoji", style="primary"),
            ],
            [make_btn("🔄 Refresh All Live Posts", "m:ref", style="success")],
            [make_btn("⬅️ Back to Panel", "m:home", style="primary")],
        ]
    }


def render_settings_keyboard(poll: dict[str, Any]) -> dict[str, Any]:
    lay = "1 / Row" if int(poll.get("layout", 1)) == 1 else "2 / Row"
    fj = "ON" if poll.get("force_join", True) else "OFF"
    vc = "ON" if poll.get("allow_change", False) else "OFF"
    ar = "ON" if poll.get("auto_remove_leave", True) else "OFF"
    sc = "ON" if poll.get("show_counts", True) else "OFF"
    ff = "ON" if poll.get("fancy_font", False) else "OFF"
    return {
        "inline_keyboard": [
            [
                make_btn(f"📐 Layout: {lay}", "tog:layout", style="primary"),
                make_btn(f"🔢 Counts: {sc}", "tog:show_counts", style="primary"),
            ],
            [
                make_btn(f"🔒 Force Join: {fj}", "tog:force_join", style="success" if fj == "ON" else None),
                make_btn(f"♻️ Change Vote: {vc}", "tog:allow_change", style="success" if vc == "ON" else None),
            ],
            [
                make_btn(f"🚪 Auto-Remove Leave: {ar}", "tog:auto_remove_leave", style="success" if ar == "ON" else None),
                make_btn(f"✨ Small-Caps Font: {ff}", "tog:fancy_font", style="success" if ff == "ON" else None),
            ],
            [
                make_btn("✏️ Title", "st:title"),
                make_btn("📝 Description", "st:desc"),
                make_btn("🖼 Banner", "st:photo"),
            ],
            [
                make_btn("📌 Poll Force Override", "st:fjchat"),
                make_btn("👥 Manage List", "st:manage"),
            ],
            [
                make_btn("🧹 Reset Votes", "st:resetask", style="danger"),
                make_btn("🗑 Delete Poll", "st:delask", style="danger"),
            ],
            [make_btn("⬅️ Back to Panel", "m:home", style="primary")],
        ]
    }
