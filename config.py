import os
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
OWNER_ID = int(os.getenv("OWNER_ID", "0").strip() or 0)
MONGO_URI = os.getenv("MONGO_URI", "").strip()
MONGO_DB_NAME = os.getenv("MONGO_DB_NAME", "sarkar_giveaway").strip() or "sarkar_giveaway"

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN missing hai!")
if not OWNER_ID:
    raise RuntimeError("OWNER_ID missing hai!")
if not MONGO_URI:
    raise RuntimeError("MONGO_URI missing hai!")
