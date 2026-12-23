# Sarkar Giveaway Bot

Channel aur group voting / giveaway bot — **green colored inline buttons**, live vote count, force join, leave karne par auto vote remove, aur MongoDB persistence ke saath.

## Deploy to Heroku

[![Deploy](https://www.herokucdn.com/deploy/button.svg)](https://heroku.com/deploy?template=https://github.com/sksahnawaj11-art/sarkar-giveaway-bot)

## Zaroori Variables
- `BOT_TOKEN` — @BotFather se token
- `OWNER_ID` — Apna Telegram numeric ID
- `MONGO_URI` — MongoDB Atlas URI
- `ADMIN_IDS` *(optional)* — Extra admins (comma-separated)
- `FORCE_JOIN_CHAT` *(optional)* — Default force-join `@username` ya `-100...` ID
- `VOTE_EMOJI_ID` *(optional)* — Custom premium emoji ID

## Setup
1. Bot ko apne Channel/Group mein **Admin** banao (**Post Messages** aur **Edit Messages** permission ke saath).
2. Bot mein `/start` bhejo — Owner Panel khul jaayega.
3. Channel/Group add karo, Naya Poll banao, Name + Number add karo, Preview dekho aur Send kar do!
