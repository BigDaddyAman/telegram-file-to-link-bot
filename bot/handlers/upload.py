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
import uuid
import os
import re
from datetime import datetime, timedelta, timezone

import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from pyrogram.enums import ParseMode
from pyrogram import filters
from bot.bot import tg_client
from app.state import UPLOAD_DIR, remove_object, s3
from bot.utils.access import is_allowed
from bot.utils.mode import get_mode, format_ttl
from config import (
    BASE_URL,
    MAX_FILE_MB,
    MAX_CONCURRENT_TRANSFERS,
    STORAGE_BACKEND,
    AWS_S3_BUCKET_NAME,
)
from db.database import Database

log = logging.getLogger(__name__)
upload_semaphore = asyncio.Semaphore(MAX_CONCURRENT_TRANSFERS)


def safe_filename(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1F]', "_", name).strip()

@tg_client.on_message(
    filters.private & (
        filters.document
        | filters.video
        | filters.audio
        | filters.photo
        | filters.animation
        | filters.voice
        | filters.video_note
    )
)
async def upload_handler(_, message):
    if not message.from_user:
        return

    if not is_allowed(message.from_user.id):
        await message.reply("🚫 Unauthorized")
        return

    status = await message.reply("📥 Queued for processing…")

    async with upload_semaphore:
        try:
            await process_upload(message, status)
        except Exception:
            log.exception("Upload failed")
            await status.edit("Upload failed. Please try again.")

async def process_upload(message, status):
    media = (
        message.document
        or message.video
        or message.audio
        or message.photo
        or message.animation
        or message.voice
        or message.video_note
    )

    file_size = getattr(media, "file_size", None)

    if MAX_FILE_MB is not None and file_size:
        max_bytes = MAX_FILE_MB * 1024 * 1024
        if file_size > max_bytes:
            size_mb = file_size / (1024 * 1024)
            await status.edit(
                "❌ **File too large**\n\n"
                f"Your file: **{size_mb:.2f} MB**\n"
                f"Max allowed: **{MAX_FILE_MB} MB**"
            )
            return

    ttl = (await get_mode(message.from_user.id))["ttl"]
    await status.edit("Downloading...")
    file_id = uuid.uuid4().hex
    name = safe_filename(getattr(media, "file_name", None) or "")
    if not name.strip(".") or message.photo:
        name = file_id + (".jpg" if message.photo else ".bin")

    # Pyrofork also creates a .temp sibling. Isolate both on the target volume.
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=UPLOAD_DIR) as directory:
        temp = Path(directory) / "payload"
        if not await message.download(file_name=str(temp)):
            await status.edit("Download failed. Please try again.")
            return
        actual = temp.stat().st_size
        if MAX_FILE_MB is not None and actual > MAX_FILE_MB * 1024 * 1024:
            await status.edit(f"File too large. Max allowed: {MAX_FILE_MB} MB")
            return
        if not actual or (file_size and actual != file_size):
            await status.edit("Incomplete download. Please try again.")
            return

        key = uuid.uuid4().hex
        if STORAGE_BACKEND == "local":
            stored_path = str(UPLOAD_DIR / key)
            os.replace(temp, stored_path)
        else:
            stored_path = key
            await asyncio.to_thread(s3.upload_file, str(temp), AWS_S3_BUCKET_NAME, key)

        expires_at = datetime.now(timezone.utc) + timedelta(seconds=ttl) if ttl else None
        try:
            await Database.pool.execute(
                """INSERT INTO files (file_id, path, name, file_size, expires_at)
                   VALUES ($1, $2, $3, $4, $5)""",
                file_id, stored_path, name, actual, expires_at,
            )
        except BaseException:
            await asyncio.to_thread(remove_object, stored_path)
            raise

    link = f"{BASE_URL}/file/{file_id}"
    try:
        await status.edit(
            f"File uploaded\nName: {name}\nSize: {actual / (1024**2):.2f} MB\n"
            f"Expires: {format_ttl(ttl)}\n\n{link}",
            parse_mode=ParseMode.DISABLED, disable_web_page_preview=True,
        )
    except Exception:
        log.exception("Could not update upload status")
        await message.reply(link, disable_web_page_preview=True)
