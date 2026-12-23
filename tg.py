import copy
import logging
from typing import Any
import aiohttp

log = logging.getLogger("sarkar.tg")


def _strip_button_styles(markup: dict[str, Any]) -> dict[str, Any]:
    cleaned = copy.deepcopy(markup)
    rows = cleaned.get("inline_keyboard", [])
    for row in rows:
        for btn in row:
            btn.pop("style", None)
            btn.pop("icon_custom_emoji_id", None)
    return cleaned


class TelegramAPI:
    def __init__(self, token: str):
        self.base = f"https://api.telegram.org/bot{token}"
        self.session: aiohttp.ClientSession | None = None

    async def start(self) -> None:
        timeout = aiohttp.ClientTimeout(total=50)
        self.session = aiohttp.ClientSession(timeout=timeout)

    async def close(self) -> None:
        if self.session:
            await self.session.close()
            self.session = None

    async def call(
        self,
        method: str,
        payload: dict[str, Any] | None = None,
        retry_no_style: bool = True,
    ) -> dict[str, Any]:
        assert self.session is not None, "Session start nahi hui!"
        body = payload or {}
        try:
            async with self.session.post(f"{self.base}/{method}", json=body) as resp:
                data = await resp.json(content_type=None)
        except Exception as exc:
            log.warning("API error on %s: %s", method, exc)
            return {"ok": False, "description": str(exc), "error_code": 0}

        if data.get("ok"):
            return data

        code = data.get("error_code", 0)
        desc = str(data.get("description", ""))

        if "message is not modified" in desc.lower():
            return {"ok": True, "not_modified": True}

        # Agar Telegram kisi wajah se button style ya emoji ID reject kare to auto fallback
        low = desc.lower()
        if (
            retry_no_style
            and code == 400
            and "reply_markup" in body
            and ("style" in low or "emoji" in low or "button" in low)
        ):
            fallback = dict(body)
            fallback["reply_markup"] = _strip_button_styles(body["reply_markup"])
            log.warning("Retrying %s without button style/emoji: %s", method, desc)
            return await self.call(method, fallback, retry_no_style=False)

        return data

    async def get_me(self) -> dict[str, Any] | None:
        res = await self.call("getMe")
        return res.get("result") if res.get("ok") else None

    async def get_updates(self, offset: int, timeout: int = 30) -> list[dict[str, Any]]:
        res = await self.call(
            "getUpdates",
            {
                "offset": offset,
                "timeout": timeout,
                "allowed_updates": ["message", "callback_query", "chat_member", "my_chat_member"],
            },
            retry_no_style=False,
        )
        return res.get("result", []) if res.get("ok") else []

    async def send_message(
        self,
        chat_id: int | str,
        text: str,
        reply_markup: dict[str, Any] | None = None,
        disable_preview: bool = True,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": disable_preview,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        return await self.call("sendMessage", payload)

    async def send_photo(
        self,
        chat_id: int | str,
        photo: str,
        caption: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "photo": photo,
            "caption": caption,
            "parse_mode": "HTML",
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        return await self.call("sendPhoto", payload)

    async def edit_message_text(
        self,
        chat_id: int | str,
        message_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        return await self.call("editMessageText", payload)

    async def edit_message_caption(
        self,
        chat_id: int | str,
        message_id: int,
        caption: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "caption": caption,
            "parse_mode": "HTML",
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        return await self.call("editMessageCaption", payload)

    async def answer_callback(self, callback_id: str, text: str = "", show_alert: bool = False) -> None:
        await self.call(
            "answerCallbackQuery",
            {"callback_query_id": callback_id, "text": text[:200], "show_alert": show_alert},
            retry_no_style=False,
        )

    async def get_chat(self, chat_id: int | str) -> dict[str, Any] | None:
        res = await self.call("getChat", {"chat_id": chat_id}, retry_no_style=False)
        return res.get("result") if res.get("ok") else None

    async def get_chat_member(self, chat_id: int | str, user_id: int) -> dict[str, Any] | None:
        res = await self.call(
            "getChatMember",
            {"chat_id": chat_id, "user_id": user_id},
            retry_no_style=False,
        )
        return res.get("result") if res.get("ok") else None

    async def is_member(self, chat_id: int | str, user_id: int) -> bool | None:
        member = await self.get_chat_member(chat_id, user_id)
        if not member:
            return None
        status = member.get("status", "")
        if status in ("creator", "administrator", "member"):
            return True
        if status == "restricted":
            return bool(member.get("is_member", False))
        return False


    async def delete_message(self, chat_id: int | str, message_id: int) -> dict[str, Any]:
        return await self.call(
            "deleteMessage",
            {"chat_id": chat_id, "message_id": message_id},
            retry_no_style=False,
        )
