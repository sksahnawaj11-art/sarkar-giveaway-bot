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

    async def init(self) -> None:
        await self.chats.create_index("chat_id", unique=True)
        await self.votes.create_index([("poll_id", 1), ("user_id", 1)], unique=True)
        await self.votes.create_index([("poll_id", 1), ("slot", 1)])
        await self.state.create_index("user_id", unique=True)

    # ---------- Global Settings (Active Poll, Force Join, Emoji, Admins) ----------
    async def get_global(self) -> dict[str, Any]:
        doc = await self.settings.find_one({"_id": "global"})
        return doc or {}

    async def set_global(self, fields: dict[str, Any]) -> None:
        await self.settings.update_one(
            {"_id": "global"},
            {"$set": fields},
            upsert=True,
        )

    async def get_active_poll_id(self) -> str | None:
        doc = await self.get_global()
        return doc.get("active_poll_id")

    async def set_active_poll_id(self, poll_id: str | None) -> None:
        await self.set_global({"active_poll_id": poll_id})

    async def get_active_poll(self) -> dict[str, Any] | None:
        pid = await self.get_active_poll_id()
        if not pid:
            return None
        return await self.polls.find_one({"_id": pid})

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

    # ---------- User Input State ----------
    async def set_state(self, user_id: int, action: str, data: dict | None = None) -> None:
        await self.state.update_one(
            {"user_id": user_id},
            {"$set": {"action": action, "data": data or {}, "updated_at": int(time.time())}},
            upsert=True,
        )

    async def get_state(self, user_id: int) -> dict[str, Any] | None:
        return await self.state.find_one({"user_id": user_id})

    async def clear_state(self, user_id: int) -> None:
        await self.state.delete_one({"user_id": user_id})

    # ---------- Saved Channels / Groups ----------
    async def save_chat(self, chat_id: int, title: str, username: str | None, chat_type: str) -> None:
        await self.chats.update_one(
            {"chat_id": chat_id},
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

    async def list_chats(self) -> list[dict[str, Any]]:
        return await self.chats.find().sort("added_at", -1).to_list(length=100)

    async def get_chat(self, chat_id: int) -> dict[str, Any] | None:
        return await self.chats.find_one({"chat_id": chat_id})

    async def delete_chat(self, chat_id: int) -> None:
        await self.chats.delete_one({"chat_id": chat_id})

    # ---------- Polls ----------
    async def create_poll(self, title: str) -> dict[str, Any]:
        poll_id = secrets.token_hex(3)
        doc = {
            "_id": poll_id,
            "title": title.strip()[:120],
            "description": "Neeche green button dabakar apne favourite naam ko vote do.",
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
        await self.set_active_poll_id(poll_id)
        return doc

    async def get_poll(self, poll_id: str) -> dict[str, Any] | None:
        return await self.polls.find_one({"_id": poll_id})

    async def list_polls(self) -> list[dict[str, Any]]:
        return await self.polls.find().sort("created_at", -1).to_list(length=50)

    async def update_poll(self, poll_id: str, fields: dict[str, Any]) -> None:
        await self.polls.update_one({"_id": poll_id}, {"$set": fields})

    async def delete_poll(self, poll_id: str) -> None:
        await self.polls.delete_one({"_id": poll_id})
        await self.votes.delete_many({"poll_id": poll_id})
        active = await self.get_active_poll_id()
        if active == poll_id:
            nxt = await self.polls.find_one(sort=[("created_at", -1)])
            await self.set_active_poll_id(nxt["_id"] if nxt else None)

    async def upsert_candidate(self, poll_id: str, slot: int, name: str) -> None:
        poll = await self.get_poll(poll_id)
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
        await self.polls.update_one({"_id": poll_id}, {"$set": {"candidates": cands}})

    async def remove_candidate(self, poll_id: str, slot: int) -> None:
        poll = await self.get_poll(poll_id)
        if not poll:
            return
        cands = [c for c in poll.get("candidates", []) if c["slot"] != slot]
        await self.polls.update_one({"_id": poll_id}, {"$set": {"candidates": cands}})
        await self.votes.delete_many({"poll_id": poll_id, "slot": slot})

    async def add_published(self, poll_id: str, chat_id: int, message_id: int, has_photo: bool) -> None:
        poll = await self.get_poll(poll_id)
        if not poll:
            return
        pub = [p for p in poll.get("published", []) if p["chat_id"] != chat_id]
        pub.append({"chat_id": chat_id, "message_id": message_id, "has_photo": has_photo})
        await self.polls.update_one(
            {"_id": poll_id},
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
        existing = await self.votes.find_one({"poll_id": poll_id, "user_id": user_id})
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
                {"poll_id": poll_id, "user_id": user_id, "slot": slot, "updated_at": now}
            )
        except DuplicateKeyError:
            return "already"
        await self.sync_counts(poll_id)
        return "ok"

    async def reset_votes(self, poll_id: str) -> None:
        await self.votes.delete_many({"poll_id": poll_id})
        await self.sync_counts(poll_id)

    async def remove_user_votes_for_chat(self, chat_id: int, user_id: int) -> list[str]:
        g = await self.get_global()
        or_clauses: list[dict[str, Any]] = [
            {"published.chat_id": chat_id},
            {"force_join_chat_id": chat_id},
        ]
        if g.get("force_join_chat_id") == chat_id:
            or_clauses.append({"force_join": True, "force_join_chat_id": None})
        polls = await self.polls.find(
            {"status": "live", "auto_remove_leave": True, "$or": or_clauses}
        ).to_list(length=50)
        affected: list[str] = []
        for poll in polls:
            res = await self.votes.delete_one({"poll_id": poll["_id"], "user_id": user_id})
            if res.deleted_count > 0:
                await self.sync_counts(poll["_id"])
                affected.append(poll["_id"])
        return affected
