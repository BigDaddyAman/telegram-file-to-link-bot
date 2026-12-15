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

from bot.utils.access import is_allowed

async def start_handler(_, message):
    if not message.from_user:
        return

    if not is_allowed(message.from_user.id):
        await message.reply(
            "🔒 **Access Restricted**\n\n"
            "This bot is private. You are not authorized to use this service."
        )
        return

    await message.reply(
        "👋 **Welcome to File to Link!**\n\n"
        "Turn your Telegram files into shareable download links "
        "that anyone can access directly from their browser.\n\n"
        "📤 Send a file to get started.\n"
        "🖼 Send photos as documents to preserve original quality.\n\n"
        "**⚙️ Link Management**\n"
        "/mode — View current expiration settings\n"
        "`/mode ttl 2h` — Set a 2-hour link expiration\n"
        "`/mode reset` — Disable link expiration\n\n"
        "🔗 **Upload. Generate. Share.**"
    )
