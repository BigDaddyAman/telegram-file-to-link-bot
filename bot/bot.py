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

import asyncio

from pyrogram import Client, filters
from pyrogram.handlers import MessageHandler

from bot.handlers.start import start_handler
from bot.handlers.upload import UploadManager
from bot.utils.mode import mode_handler
from config import API_ID, API_HASH, BOT_TOKEN, MAX_CONCURRENT_TRANSFERS


async def create_bot() -> Client:
    client = Client(
        "filelink_bot",
        api_id=API_ID,
        api_hash=API_HASH,
        bot_token=BOT_TOKEN,
        in_memory=True,
        max_concurrent_transmissions=MAX_CONCURRENT_TRANSFERS,
    )
    client.uploads = UploadManager()
    commands = filters.private & filters.text
    media = (
        filters.document | filters.video | filters.audio | filters.photo
        | filters.animation | filters.voice | filters.video_note
    )
    handlers = (
        MessageHandler(start_handler, commands & filters.command("start")),
        MessageHandler(mode_handler, commands & filters.command("mode")),
        MessageHandler(client.uploads.upload_handler, filters.private & media),
    )
    for handler in handlers:
        client.add_handler(handler)
    await asyncio.sleep(0)
    if not all(h in client.dispatcher.groups.get(0, ()) for h in handlers):
        raise RuntimeError("Telegram handlers failed to register")
    return client
