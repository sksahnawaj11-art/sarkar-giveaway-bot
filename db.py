import secrets
import time
from typing import Any
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import DuplicateKeyError


class Database:
    def __init__(self, uri: str, db_name: str):
        self.client = AsyncIOMotorClient(uri)
        self.db = self.client[db_name]
        self.users = self.db.users
        self.bot_chats = self.db.bot_chats
        self.chats = self.db.chats
        self.polls = self.db.polls
        self.votes = self.db.votes
        self.state = self.db.state
        self.settings = self.db.settings
        self.join_requests = self.db.join_requests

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

        await self.users.create_index("user_id", unique=True)
        await self.bot_chats.create_index("chat_id", unique=True)
        await self.chats.create_index([("owner_id", 1), ("chat_id", 1)], unique=True)
        await self.polls.create_index([("owner_id", 1), ("created_at", -1)])
        await self.votes.create_index([("poll_id", 1), ("user_id", 1)], unique=True)
        await self.votes.create_index([("poll_id", 1), ("slot", 1)])
        await self.state.create_index("user_id", unique=True)
        await self.join_requests.create_index([("chat_id", 1), ("user_id", 1)], unique=True)

        await self.delete_ended_polls()

    # ---------- Global Settings (Owner Force Join & Log Group) ----------
    async def get_global(self) -> dict[str, Any]:
        return await self.settings.find_one({"_id": "global"}) or {}

    async def set_global(self, fields: dict[str, Any]) -> None:
        await self.settings.update_one({"_id": "global"}, {"$set": fields}, upsert=True)

    # ---------- Per-User Settings ----------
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

    # ---------- Bot Users ----------
    async def upsert_user(self, user_id: int, first_name: str, username: str | None) -> tuple[bool, bool]:
        uid = int(user_id)
        now = int(time.time())
        existing = await self.users.find_one({"user_id": uid}, {"last_seen": 1})
        is_new = existing is None
        is_revisit = bool(existing and (now - int(existing.get("last_seen", 0))) >= 120)
        await self.users.update_one(
            {"user_id": uid},
            {
                "$set": {
                    "first_name": (first_name or "User")[:80],
                    "username": username or None,
                    "last_seen": now,
                    "blocked": False,
                },
                "$setOnInsert": {"joined_at": now},
            },
            upsert=True,
        )
        return is_new, is_revisit

    async def get_user(self, user_id: int) -> dict[str, Any] | None:
        return await self.users.find_one({"user_id": int(user_id)})

    async def set_user_blocked(self, user_id: int, blocked: bool) -> None:
        await self.users.update_one(
            {"user_id": int(user_id)},
            {"$set": {"blocked": bool(blocked)}},
        )

    async def get_broadcast_user_ids(self) -> list[int]:
        docs = await self.users.find({"blocked": {"$ne": True}}, {"user_id": 1}).to_list(length=50000)
        return [int(d["user_id"]) for d in docs if "user_id" in d]

    # ---------- Bot Added Channels & Groups ----------
    async def upsert_bot_chat(
        self,
        chat_id: int,
        title: str,
        username: str | None,
        chat_type: str,
        added_by: int | None,
        status: str,
        can_post: bool,
        added_by_name: str = "",
        added_by_username: str | None = None,
    ) -> None:
        set_fields: dict[str, Any] = {
            "title": (title or str(chat_id))[:120],
            "username": username or None,
            "chat_type": chat_type or "channel",
            "status": status,
            "can_post": bool(can_post),
            "updated_at": int(time.time()),
        }
        if added_by:
            set_fields["added_by"] = int(added_by)
        if added_by_name:
            set_fields["added_by_name"] = added_by_name[:80]
        if added_by_username is not None:
            set_fields["added_by_username"] = added_by_username or None
        await self.bot_chats.update_one(
            {"chat_id": int(chat_id)},
            {"$set": set_fields},
            upsert=True,
        )

    async def mark_bot_chat_status(self, chat_id: int, status: str) -> None:
        await self.bot_chats.update_one(
            {"chat_id": int(chat_id)},
            {"$set": {"status": status, "updated_at": int(time.time())}},
        )

    async def get_all_channel_records(self, chat_kind: str | None = None) -> list[dict[str, Any]]:
        merged: dict[int, dict[str, Any]] = {}
        dead_ids: set[int] = set()

        async for b in self.bot_chats.find({}):
            cid = int(b["chat_id"])
            st = b.get("status", "")
            if st in ("left", "kicked"):
                dead_ids.add(cid)
                continue
            merged[cid] = {
                "chat_id": cid,
                "title": b.get("title") or str(cid),
                "username": b.get("username"),
                "chat_type": b.get("chat_type") or "channel",
                "status": st or "unknown",
                "added_by": b.get("added_by"),
                "added_by_name": b.get("added_by_name") or "",
                "added_by_username": b.get("added_by_username"),
                "owners": [int(b["added_by"])] if b.get("added_by") else [],
            }

        async for ch in self.chats.find({}):
            cid = int(ch["chat_id"])
            if cid in dead_ids:
                continue
            oid = int(ch.get("owner_id", 0))
            if cid not in merged:
                merged[cid] = {
                    "chat_id": cid,
                    "title": ch.get("title") or str(cid),
                    "username": ch.get("username"),
                    "chat_type": ch.get("chat_type") or "channel",
                    "status": "saved",
                    "added_by": oid or None,
                    "added_by_name": "",
                    "added_by_username": None,
                    "owners": [oid] if oid else [],
                }
            elif oid and oid not in merged[cid]["owners"]:
                merged[cid]["owners"].append(oid)

        records = list(merged.values())
        if chat_kind == "channel":
            records = [r for r in records if r.get("chat_type") == "channel"]
        elif chat_kind == "group":
            records = [r for r in records if r.get("chat_type") in ("group", "supergroup")]
        records.sort(key=lambda r: r["title"].lower())
        return records

    async def get_all_broadcast_channels(
        self,
        exclude_chat_id: int | None = None,
        chat_kind: str | None = None,
    ) -> list[dict[str, Any]]:
        recs = await self.get_all_channel_records(chat_kind=chat_kind)
        ex = int(exclude_chat_id) if exclude_chat_id else None
        return [r for r in recs if ex is None or int(r["chat_id"]) != ex]

    async def get_user_all_chats(self, user_id: int) -> list[dict[str, Any]]:
        uid = int(user_id)
        found: dict[int, dict[str, Any]] = {}
        async for ch in self.chats.find({"owner_id": uid}):
            cid = int(ch["chat_id"])
            found[cid] = {
                "chat_id": cid,
                "title": ch.get("title") or str(cid),
                "username": ch.get("username"),
                "chat_type": ch.get("chat_type") or "channel",
                "tag": "saved",
            }
        async for b in self.bot_chats.find({"added_by": uid, "status": {"$nin": ["left", "kicked"]}}):
            cid = int(b["chat_id"])
            if cid not in found:
                found[cid] = {
                    "chat_id": cid,
                    "title": b.get("title") or str(cid),
                    "username": b.get("username"),
                    "chat_type": b.get("chat_type") or "channel",
                    "tag": "auto",
                }
        return list(found.values())

    # ---------- Owner Stats ----------
    async def get_global_stats(self) -> dict[str, int]:
        total_users = await self.users.count_documents({})
        blocked_users = await self.users.count_documents({"blocked": True})
        all_recs = await self.get_all_channel_records()
        total_channels = sum(1 for r in all_recs if r.get("chat_type") == "channel")
        total_groups = sum(1 for r in all_recs if r.get("chat_type") in ("group", "supergroup"))
        total_polls = await self.polls.count_documents({})
        live_polls = await self.polls.count_documents({"status": "live"})
        ended_polls = await self.polls.count_documents({"status": "ended"})
        draft_polls = max(0, total_polls - live_polls - ended_polls)
        total_votes = await self.votes.count_documents({})
        return {
            "total_users": int(total_users),
            "blocked_users": int(blocked_users),
            "total_channels": int(total_channels),
            "total_groups": int(total_groups),
            "total_chats": int(len(all_recs)),
            "total_polls": int(total_polls),
            "live_polls": int(live_polls),
            "ended_polls": int(ended_polls),
            "draft_polls": int(draft_polls),
            "total_votes": int(total_votes),
        }

    async def get_user_summaries(self) -> list[dict[str, Any]]:
        dead_ids: set[int] = set()
        user_chats: dict[int, dict[int, str]] = {}

        async for b in self.bot_chats.find({}):
            cid = int(b["chat_id"])
            if b.get("status") in ("left", "kicked"):
                dead_ids.add(cid)
                continue
            if b.get("added_by"):
                user_chats.setdefault(int(b["added_by"]), {})[cid] = b.get("chat_type") or "channel"

        async for ch in self.chats.find({}, {"owner_id": 1, "chat_id": 1, "chat_type": 1}):
            cid = int(ch["chat_id"])
            if cid in dead_ids:
                continue
            oid = int(ch.get("owner_id", 0))
            if oid:
                user_chats.setdefault(oid, {})[cid] = ch.get("chat_type") or "channel"

        poll_stats: dict[int, dict[str, int]] = {}
        async for p in self.polls.find({}, {"owner_id": 1, "status": 1, "candidates.votes": 1}):
            oid = int(p.get("owner_id", 0))
            st = poll_stats.setdefault(oid, {"total": 0, "live": 0, "votes": 0})
            st["total"] += 1
            if p.get("status") == "live":
                st["live"] += 1
            st["votes"] += sum(int(c.get("votes", 0)) for c in p.get("candidates", []))

        users_map: dict[int, dict[str, Any]] = {}
        async for u in self.users.find({}):
            uid = int(u["user_id"])
            users_map[uid] = {
                "user_id": uid,
                "first_name": u.get("first_name") or "User",
                "username": u.get("username"),
                "joined_at": int(u.get("joined_at", 0)),
                "last_seen": int(u.get("last_seen", 0)),
                "blocked": bool(u.get("blocked", False)),
            }

        for extra_uid in set(user_chats.keys()) | set(poll_stats.keys()):
            if extra_uid and extra_uid not in users_map:
                users_map[extra_uid] = {
                    "user_id": extra_uid,
                    "first_name": f"User {extra_uid}",
                    "username": None,
                    "joined_at": 0,
                    "last_seen": 0,
                    "blocked": False,
                }

        items: list[dict[str, Any]] = []
        for uid, info in users_map.items():
            cmap = user_chats.get(uid, {})
            ch_n = sum(1 for t in cmap.values() if t == "channel")
            gr_n = sum(1 for t in cmap.values() if t in ("group", "supergroup"))
            ps = poll_stats.get(uid, {"total": 0, "live": 0, "votes": 0})
            info["channels"] = ch_n
            info["groups"] = gr_n
            info["polls"] = ps["total"]
            info["live_polls"] = ps["live"]
            info["votes"] = ps["votes"]
            items.append(info)

        items.sort(key=lambda x: (-x["live_polls"], -(x["channels"] + x["groups"]), -x["polls"], -x["last_seen"]))
        return items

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

    # ---------- Saved Channels / Groups (Per User) ----------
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

    # ---------- Polls (Per User) ----------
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

    async def delete_poll(self, poll_id: str, owner_id: int | None = None) -> None:
        poll = await self.get_poll(poll_id, owner_id=owner_id)
        if not poll:
            return
        real_oid = int(poll.get("owner_id", 0))
        await self.polls.delete_one({"_id": poll_id})
        await self.votes.delete_many({"poll_id": poll_id})
        if real_oid and await self.get_active_poll_id(real_oid) == poll_id:
            await self.set_active_poll_id(real_oid, None)

    async def delete_all_polls(self, owner_id: int) -> list[dict[str, Any]]:
        oid = int(owner_id)
        polls = await self.polls.find({"owner_id": oid}).to_list(length=1000)
        if not polls:
            await self.set_active_poll_id(oid, None)
            return []
        pids = [p["_id"] for p in polls]
        await self.votes.delete_many({"poll_id": {"$in": pids}})
        await self.polls.delete_many({"owner_id": oid})
        await self.set_active_poll_id(oid, None)
        return polls

    async def delete_ended_polls(self) -> int:
        ended = await self.polls.find({"status": "ended"}, {"_id": 1, "owner_id": 1}).to_list(length=1000)
        if not ended:
            return 0
        pids = [p["_id"] for p in ended]
        await self.votes.delete_many({"poll_id": {"$in": pids}})
        await self.polls.delete_many({"_id": {"$in": pids}})
        await self.settings.update_many(
            {"active_poll_id": {"$in": pids}},
            {"$set": {"active_poll_id": None}},
        )
        return len(pids)

    async def update_published(self, poll_id: str, published: list[dict[str, Any]]) -> None:
        await self.polls.update_one({"_id": poll_id}, {"$set": {"published": published}})

    async def remove_published_chat(self, chat_id: int) -> list[str]:
        cid = int(chat_id)
        polls = await self.polls.find({"published.chat_id": cid}).to_list(length=500)
        deleted_titles: list[str] = []
        for p in polls:
            alive = [x for x in p.get("published", []) if int(x.get("chat_id", 0)) != cid]
            if not alive:
                await self.delete_poll(p["_id"], owner_id=int(p.get("owner_id", 0)))
                deleted_titles.append(p.get("title", p["_id"]))
            else:
                await self.update_published(p["_id"], alive)
        return deleted_titles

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

    # ---------- Join Requests (Force Join Request Links) ----------
    async def save_join_request(self, chat_id: int, user_id: int, invite_link: str = "") -> None:
        await self.join_requests.update_one(
            {"chat_id": int(chat_id), "user_id": int(user_id)},
            {
                "$set": {
                    "status": "pending",
                    "invite_link": (invite_link or "")[:200],
                    "requested_at": int(time.time()),
                }
            },
            upsert=True,
        )

    async def has_join_request(self, chat_id: int, user_id: int) -> bool:
        doc = await self.join_requests.find_one(
            {"chat_id": int(chat_id), "user_id": int(user_id), "status": "pending"},
            {"_id": 1},
        )
        return doc is not None

    async def delete_join_request(self, chat_id: int, user_id: int) -> int:
        res = await self.join_requests.delete_one(
            {"chat_id": int(chat_id), "user_id": int(user_id)}
        )
        return int(res.deleted_count)

    async def clear_join_requests(self, chat_id: int | None = None) -> int:
        q = {"chat_id": int(chat_id)} if chat_id is not None else {}
        res = await self.join_requests.delete_many(q)
        return int(res.deleted_count)

    async def count_join_requests(self, chat_id: int | None = None) -> int:
        q: dict[str, Any] = {"status": "pending"}
        if chat_id is not None:
            q["chat_id"] = int(chat_id)
        return int(await self.join_requests.count_documents(q))
