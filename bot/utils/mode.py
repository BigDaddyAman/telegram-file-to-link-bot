# Copyright 2025 Aman
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

import re
from pyrogram import filters
from bot.bot import tg_client
from cache.redis import redis_client
from db.database import Database
from admin.settings_store import set_setting
from bot.utils.access import is_allowed

async def get_mode(user_id: int) -> dict:
    key = f"mode:{user_id}"
    ttl = await Database.pool.fetchval("SELECT value FROM settings WHERE key=$1", key)
    if ttl is None:
        # Migrate an existing preference without overwriting a concurrent /mode.
        ttl = await redis_client.hget(key, "ttl")
        if ttl is None:
            return {"ttl": 0}
        ttl = await Database.pool.fetchval(
            """INSERT INTO settings (key, value) VALUES ($1, $2)
               ON CONFLICT (key) DO UPDATE SET value=settings.value RETURNING value""",
            key, ttl,
        )
    return {"ttl": int(ttl)}


def parse_ttl(value: str) -> int:
    """
    Parse TTL string to seconds.
    Supported:
      30   -> 30 minutes
      2h   -> 2 hours
      1d   -> 1 day
      0    -> never expire
    """
    m = re.match(r"^(\d+)([mhd]?)$", value.lower())
    if not m:
        return -1

    amount, unit = m.groups()
    amount = int(amount)

    if amount == 0:
        return 0
    if unit == "h":
        return amount * 3600
    if unit == "d":
        return amount * 86400

    return amount * 60


def format_ttl(seconds: int) -> str:
    if seconds == 0:
        return "Never"
    parts = []
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60), ("second", 1)):
        amount, seconds = divmod(seconds, size)
        if amount:
            parts.append(f"{amount} {unit}" + ("s" if amount != 1 else ""))
    return " ".join(parts)


@tg_client.on_message(filters.private & filters.command("mode"))
async def mode_handler(_, message):
    if not message.from_user:
        return

    user_id = message.from_user.id
    if not is_allowed(user_id):
        await message.reply("🚫 Admin only")
        return

    args = message.text.split()
    key = f"mode:{user_id}"
    if len(args) == 1:
        user = await get_mode(user_id)
        
        if user["ttl"] > 0:
            current = user["ttl"]
            source = "👤 Your TTL"
        else:
            current = 0
            source = "♾ No expiration"

        await message.reply(
            "📌 **Mode (TTL)**\n\n"
            f"Effective TTL: **{format_ttl(current)}**\n"
            f"{source}\n\n"
            "Set expiration for your uploads:\n"
            "`/mode ttl 30` → 30 minutes\n"
            "`/mode ttl 2h` → 2 hours\n"
            "`/mode ttl 1d` → 1 day\n"
            "`/mode ttl 0` → Never expire\n\n"
            "`/mode reset`"
        )
        return

    cmd = args[1].lower()

    if cmd == "ttl":
        if len(args) != 3:
            await message.reply("❌ Usage: `/mode ttl <minutes|h|d>`")
            return

        ttl_seconds = parse_ttl(args[2])

        if ttl_seconds < 0:
            await message.reply(
                "❌ Invalid TTL format\n\n"
                "Examples:\n"
                "`/mode ttl 30`\n"
                "`/mode ttl 2h`\n"
                "`/mode ttl 1d`\n"
                "`/mode ttl 0`"
            )
            return

        if ttl_seconds > 30 * 86400:
            await message.reply("❌ Max TTL is 30 days")
            return

        await set_setting(key, str(ttl_seconds))

        await message.reply(
            "⏳ TTL disabled"
            if ttl_seconds == 0
            else f"⏳ TTL set to **{format_ttl(ttl_seconds)}**"
        )
        return
    
    if cmd == "reset":
        await set_setting(key, "0")
        await message.reply("♻️ Mode reset (Never expire)")
        return

    await message.reply("❌ Unknown command")
