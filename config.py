import os
from dotenv import load_dotenv

load_dotenv()


def _parse_int_set(raw: str) -> set[int]:
    ids: set[int] = set()
    for part in raw.replace(" ", "").split(","):
        if part and part.lstrip("-").isdigit():
            ids.add(int(part))
    return ids


BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
OWNER_ID = int(os.getenv("OWNER_ID", "0").strip() or 0)
MONGO_URI = os.getenv("MONGO_URI", "").strip()
MONGO_DB_NAME = os.getenv("MONGO_DB_NAME", "sarkar_giveaway").strip() or "sarkar_giveaway"

ADMIN_IDS = _parse_int_set(os.getenv("ADMIN_IDS", ""))
if OWNER_ID:
    ADMIN_IDS.add(OWNER_ID)

DEFAULT_FORCE_JOIN = os.getenv("FORCE_JOIN_CHAT", "").strip()
VOTE_EMOJI_ID = os.getenv("VOTE_EMOJI_ID", "").strip()

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN missing hai!")
if not OWNER_ID:
    raise RuntimeError("OWNER_ID missing hai!")
if not MONGO_URI:
    raise RuntimeError("MONGO_URI missing hai!")
