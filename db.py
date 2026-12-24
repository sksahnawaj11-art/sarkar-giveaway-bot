import secrets
import time
from typing import Any
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import DuplicateKeyError


class Database:
    def __init__(self, uri: str, db_name: str):
        self.client = AsyncIOMotorClient(uri)
        self.db = self.client[db_name]
        self.chats = self.db.chats
        self.polls = self.db.polls
        self.votes = self.db.votes
        self.state = self.db.state
        self.settings = self.db.settings

    async def init(self, owner_id: int = 0) -> None:
        if owner_id:
            oid = int(owner_id)
            await self.chats.update_many(
                {"owner_id": {"$exists": False}},
                {"$set": {"owner_id": oid}},
            )
            await self.polls.update_many(
                {"owner_id": {"$exists": False}},
                {"$set": {"owner_id": oid}},
            )
            if not await self.settings.find_one({"_id": f"u:{oid}"}):
                g = await self.get_global()
                await self.settings.update_one(
                    {"_id": f"u:{oid}"},
                    {
                        "$set": {
                            "active_poll_id": g.get("active_poll_id"),
                            "vote_emoji_text": g.get("vote_emoji_text", ""),
                            "vote_emoji_id": g.get("vote_emoji_id", ""),
                        }
                    },
                    upsert=True,
                )

        try:
            await self.chats.drop_index("chat_id_1")
        except Exception:
            pass

        await self.chats.create_index([("owner_id", 1), ("chat_id", 1)], unique=True)
        await self.polls.create_index([("owner_id", 1), ("created_at", -1)])
        await self.votes.create_index([("poll_id", 1), ("user_id", 1)], unique=True)
        await self.votes.create_index([("poll_id", 1), ("slot", 1)])
        await self.state.create_index("user_id", unique=True)

    # ---------- Global Admins (Sirf Main Owner control) ----------
    async def get_global(self) -> dict[str, Any]:
        return await self.settings.find_one({"_id": "global"}) or {}

    async def set_global(self, fields: dict[str, Any]) -> None:
        await self.settings.update_one({"_id": "global"}, {"$set": fields}, upsert=True)

    async def get_admin_ids(self, owner_id: int) -> set[int]:
        doc = await self.get_global()
        ids = {int(x) for x in doc.get("admin_ids", []) if str(x).isdigit()}
        if owner_id:
            ids.add(int(owner_id))
        return ids

    async def add_admin(self, user_id: int) -> None:
        await self.settings.update_one(
            {"_id": "global"},
            {"$addToSet": {"admin_ids": int(user_id)}},
            upsert=True,
        )

    async def remove_admin(self, user_id: int) -> None:
        await self.settings.update_one(
            {"_id": "global"},
            {"$pull": {"admin_ids": int(user_id)}},
        )

    # ---------- Per-User Settings (Alag active poll & emoji) ----------
    async def get_user_cfg(self, user_id: int) -> dict[str, Any]:
        return await self.settings.find_one({"_id": f"u:{int(user_id)}"}) or {}

    async def set_user_cfg(self, user_id: int, fields: dict[str, Any]) -> None:
        await self.settings.update_one(
            {"_id": f"u:{int(user_id)}"},
            {"$set": fields},
            upsert=True,
        )

    async def get_active_poll_id(self, user_id: int) -> str | None:
        return (await self.get_user_cfg(user_id)).get("active_poll_id")

    async def set_active_poll_id(self, user_id: int, poll_id: str | None) -> None:
        await self.set_user_cfg(user_id, {"active_poll_id": poll_id})

    async def get_active_poll(self, user_id: int) -> dict[str, Any] | None:
        pid = await self.get_active_poll_id(user_id)
        if not pid:
            return None
        return await self.polls.find_one({"_id": pid, "owner_id": int(user_id)})

    # ---------- User Input State ----------
    async def set_state(self, user_id: int, action: str, data: dict | None = None) -> None:
        await self.state.update_one(
            {"user_id": int(user_id)},
            {"$set": {"action": action, "data": data or {}, "updated_at": int(time.time())}},
            upsert=True,
        )

    async def get_state(self, user_id: int) -> dict[str, Any] | None:
        return await self.state.find_one({"user_id": int(user_id)})

    async def clear_state(self, user_id: int) -> None:
        await self.state.delete_one({"user_id": int(user_id)})

    # ---------- Saved Channels / Groups (Per Admin) ----------
    async def save_chat(
        self,
        owner_id: int,
        chat_id: int,
        title: str,
        username: str | None,
        chat_type: str,
    ) -> None:
        await self.chats.update_one(
            {"owner_id": int(owner_id), "chat_id": int(chat_id)},
            {
                "$set": {
                    "title": title,
                    "username": username,
                    "chat_type": chat_type,
                    "added_at": int(time.time()),
                }
            },
            upsert=True,
        )

    async def list_chats(self, owner_id: int) -> list[dict[str, Any]]:
        return (
            await self.chats.find({"owner_id": int(owner_id)})
            .sort("added_at", -1)
            .to_list(length=100)
        )

    async def get_chat(self, owner_id: int, chat_id: int) -> dict[str, Any] | None:
        return await self.chats.find_one({"owner_id": int(owner_id), "chat_id": int(chat_id)})

    async def delete_chat(self, owner_id: int, chat_id: int) -> None:
        await self.chats.delete_one({"owner_id": int(owner_id), "chat_id": int(chat_id)})

    # ---------- Polls (Per Admin) ----------
    async def create_poll(self, owner_id: int, title: str) -> dict[str, Any]:
        oid = int(owner_id)
        poll_id = secrets.token_hex(3)
        doc = {
            "_id": poll_id,
            "owner_id": oid,
            "title": title.strip()[:120],
            "description": "",
            "photo_file_id": None,
            "candidates": [],
            "layout": 1,
            "force_join": True,
            "force_join_chat": "",
            "force_join_chat_id": None,
            "allow_change": False,
            "auto_remove_leave": True,
            "fancy_font": False,
            "show_counts": True,
            "status": "draft",
            "winner_text": "",
            "published": [],
            "created_at": int(time.time()),
        }
        await self.polls.insert_one(doc)
        await self.set_active_poll_id(oid, poll_id)
        return doc

    async def get_poll(self, poll_id: str, owner_id: int | None = None) -> dict[str, Any] | None:
        q: dict[str, Any] = {"_id": poll_id}
        if owner_id is not None:
            q["owner_id"] = int(owner_id)
        return await self.polls.find_one(q)

    async def list_polls(self, owner_id: int) -> list[dict[str, Any]]:
        return (
            await self.polls.find({"owner_id": int(owner_id)})
            .sort("created_at", -1)
            .to_list(length=50)
        )

    async def update_poll(
        self,
        poll_id: str,
        fields: dict[str, Any],
        owner_id: int | None = None,
    ) -> None:
        q: dict[str, Any] = {"_id": poll_id}
        if owner_id is not None:
            q["owner_id"] = int(owner_id)
        await self.polls.update_one(q, {"$set": fields})

    async def delete_poll(self, poll_id: str, owner_id: int) -> None:
        oid = int(owner_id)
        res = await self.polls.delete_one({"_id": poll_id, "owner_id": oid})
        if res.deleted_count == 0:
            return
        await self.votes.delete_many({"poll_id": poll_id})
        if await self.get_active_poll_id(oid) == poll_id:
            nxt = await self.polls.find_one({"owner_id": oid}, sort=[("created_at", -1)])
            await self.set_active_poll_id(oid, nxt["_id"] if nxt else None)

    async def upsert_candidate(self, poll_id: str, slot: int, name: str, owner_id: int) -> None:
        oid = int(owner_id)
        poll = await self.get_poll(poll_id, owner_id=oid)
        if not poll:
            return
        name = name.strip()[:45]
        cands = list(poll.get("candidates", []))
        updated = False
        for c in cands:
            if c["slot"] == slot:
                c["name"] = name
                updated = True
                break
        if not updated:
            cands.append({"slot": slot, "name": name, "votes": 0})
        cands.sort(key=lambda x: x["slot"])
        await self.polls.update_one({"_id": poll_id, "owner_id": oid}, {"$set": {"candidates": cands}})

    async def remove_candidate(self, poll_id: str, slot: int, owner_id: int) -> None:
        oid = int(owner_id)
        poll = await self.get_poll(poll_id, owner_id=oid)
        if not poll:
            return
        cands = [c for c in poll.get("candidates", []) if c["slot"] != slot]
        await self.polls.update_one({"_id": poll_id, "owner_id": oid}, {"$set": {"candidates": cands}})
        await self.votes.delete_many({"poll_id": poll_id, "slot": slot})

    async def add_published(
        self,
        poll_id: str,
        chat_id: int,
        message_id: int,
        has_photo: bool,
        owner_id: int,
    ) -> None:
        oid = int(owner_id)
        poll = await self.get_poll(poll_id, owner_id=oid)
        if not poll:
            return
        pub = [p for p in poll.get("published", []) if int(p["chat_id"]) != int(chat_id)]
        pub.append({"chat_id": int(chat_id), "message_id": int(message_id), "has_photo": has_photo})
        await self.polls.update_one(
            {"_id": poll_id, "owner_id": oid},
            {"$set": {"published": pub, "status": "live", "winner_text": ""}},
        )

    # ---------- Votes ----------
    async def sync_counts(self, poll_id: str) -> dict[str, Any] | None:
        poll = await self.get_poll(poll_id)
        if not poll:
            return None
        pipeline = [
            {"$match": {"poll_id": poll_id}},
            {"$group": {"_id": "$slot", "count": {"$sum": 1}}},
        ]
        counts: dict[int, int] = {}
        async for row in self.votes.aggregate(pipeline):
            counts[int(row["_id"])] = int(row["count"])
        cands = list(poll.get("candidates", []))
        for c in cands:
            c["votes"] = counts.get(int(c["slot"]), 0)
        cands.sort(key=lambda x: x["slot"])
        await self.polls.update_one({"_id": poll_id}, {"$set": {"candidates": cands}})
        poll["candidates"] = cands
        return poll

    async def cast_vote(self, poll_id: str, user_id: int, slot: int, allow_change: bool) -> str:
        existing = await self.votes.find_one({"poll_id": poll_id, "user_id": int(user_id)})
        now = int(time.time())
        if existing:
            if existing["slot"] == slot:
                return "same"
            if not allow_change:
                return "already"
            await self.votes.update_one(
                {"_id": existing["_id"]},
                {"$set": {"slot": slot, "updated_at": now}},
            )
            await self.sync_counts(poll_id)
            return "changed"
        try:
            await self.votes.insert_one(
                {"poll_id": poll_id, "user_id": int(user_id), "slot": slot, "updated_at": now}
            )
        except DuplicateKeyError:
            return "already"
        await self.sync_counts(poll_id)
        return "ok"

    async def reset_votes(self, poll_id: str) -> None:
        await self.votes.delete_many({"poll_id": poll_id})
        await self.sync_counts(poll_id)

    async def remove_user_votes_for_chat(self, chat_id: int, user_id: int) -> list[str]:
        polls = await self.polls.find(
            {"status": "live", "published.chat_id": int(chat_id)}
        ).to_list(length=50)
        affected: list[str] = []
        for poll in polls:
            res = await self.votes.delete_one({"poll_id": poll["_id"], "user_id": int(user_id)})
            if res.deleted_count > 0:
                await self.sync_counts(poll["_id"])
                affected.append(poll["_id"])
        return affected
