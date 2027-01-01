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
import errno
import logging
import os
import re
import shutil
import uuid
from contextlib import ExitStack, aclosing, contextmanager
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory

from pyrogram.enums import ParseMode
from pyrogram.errors import FloodWait, FloodPremiumWait, MessageNotModified
from pyrogram.types import LinkPreviewOptions

from app.state import UPLOAD_DIR, TEMP_PREFIX, discard_pending, s3
from bot.utils.access import is_allowed
from bot.utils.mode import get_mode, format_ttl
from config import (
    AWS_S3_BUCKET_NAME, BASE_URL, MAX_CONCURRENT_TRANSFERS, MAX_FILE_MB,
    MAX_PENDING_UPLOADS, MIN_FREE_DISK_MB, STORAGE_BACKEND,
)
from db.database import STORAGE_TARGET, Database

log = logging.getLogger(__name__)
MIB = 1024 * 1024
FLOOD_ERRORS = (FloodWait, FloodPremiumWait)
reserved_bytes = 0


def format_file_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < MIB:
        return f"{size / 1024:.2f} KB"
    if size < 1024 * MIB:
        return f"{size / MIB:.2f} MB"
    return f"{size / (1024 * MIB):.2f} GB"


def safe_filename(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1F]', "_", name).strip()


async def notify(send, text, *, final=False, **kwargs):
    for attempt in range(2):
        try:
            async with asyncio.timeout(15 if final else 4):
                return await send(text, **kwargs)
        except MessageNotModified:
            return True
        except FLOOD_ERRORS as exc:
            log.warning("Telegram notification delayed by %s seconds", exc.value)
            if not final or attempt or exc.value > 10:
                raise
            await asyncio.sleep(exc.value)
        except OSError:
            log.exception("Telegram notification failed")
            if not final or attempt:
                return None
            await asyncio.sleep(1)
        except Exception:
            log.exception("Could not update upload status")
            return None


async def safe_edit(status, text, *, message=None):
    try:
        if status and await notify(status.edit, text):
            return
        if message:
            await notify(message.reply, text)
    except FLOOD_ERRORS:
        return


async def deliver_link(message, status, response, link):
    preview = LinkPreviewOptions(is_disabled=True)
    options = dict(parse_mode=ParseMode.HTML, link_preview_options=preview, final=True)
    try:
        if status and await notify(status.edit, response, **options):
            return
        if await notify(message.reply, response, **options):
            return
        if await notify(message.reply, link, final=True, parse_mode=ParseMode.DISABLED,
                        link_preview_options=preview):
            return
    except FLOOD_ERRORS:
        log.exception("Telegram throttled download link delivery")
    log.error("Upload published but link delivery failed for Telegram message %s", getattr(message, "id", None))


class PublicationUncertain(Exception):
    pass


class UploadManager:
    def __init__(self):
        self.slots = asyncio.Semaphore(MAX_CONCURRENT_TRANSFERS)
        self.tasks = set()
        self.closing = False

    async def upload_handler(self, client, message):
        if not message.from_user or self.closing:
            return
        if not is_allowed(message.from_user.id):
            await safe_edit(None, "🚫 Unauthorized", message=message)
            return
        if len(self.tasks) >= MAX_CONCURRENT_TRANSFERS + MAX_PENDING_UPLOADS:
            await safe_edit(None, "Uploads are busy. Please try again later.", message=message)
            return
        task = asyncio.create_task(self.run(client, message))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def run(self, client, message):
        status = None
        try:
            try:
                status = await notify(message.reply, "📥 Queued for processing…")
            except FLOOD_ERRORS:
                pass
            async with self.slots:
                await process_upload(message, status, client)
        except PublicationUncertain:
            log.exception("Could not confirm upload publication")
            await safe_edit(status, "Upload status is uncertain. Please check before retrying.", message=message)
        except FLOOD_ERRORS as exc:
            log.exception("Telegram limited the download")
            await safe_edit(status, f"Telegram is busy. Retry in {exc.value} seconds.", message=message)
        except Exception as exc:
            log.exception("Upload failed")
            if isinstance(exc, OSError) and exc.errno in {errno.ENOSPC, errno.EDQUOT}:
                text = "Insufficient storage. Please try again later."
            else:
                text = "Upload failed. Please try again."
            await safe_edit(status, text, message=message)

    async def close(self):
        self.closing = True
        if self.tasks:
            _, pending = await asyncio.wait(self.tasks, timeout=20)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)


@contextmanager
def reserve_space(size):
    global reserved_bytes
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(UPLOAD_DIR).free < size + reserved_bytes + MIN_FREE_DISK_MB * MIB:
        raise OSError(errno.ENOSPC, "Insufficient temporary space")
    reserved_bytes += size
    try:
        yield
    finally:
        reserved_bytes -= size


async def download(client, message, dest, expected):
    for attempt in range(2):
        try:
            total = 0
            with dest.open("wb") as output:
                async with aclosing(client.stream_media(message)) as stream:
                    async for chunk in stream:
                        total += len(chunk)
                        if total > expected:
                            return False
                        output.write(chunk)
            return total == expected and dest.stat().st_size == expected
        except FLOOD_ERRORS as exc:
            if attempt or exc.value > 10:
                raise
            log.warning("Telegram download delayed by %s seconds", exc.value)
            await asyncio.sleep(exc.value)
        except OSError as exc:
            if attempt or not isinstance(exc, (ConnectionError, TimeoutError)):
                raise
            log.exception("Retrying interrupted Telegram download")
            await asyncio.sleep(1)


def clean_directory(directory):
    try:
        directory.cleanup()
    except OSError:
        log.exception("Could not clean temporary upload directory")


def store_s3(temp, key, resources):
    with resources:
        s3.upload_file(str(temp), AWS_S3_BUCKET_NAME, key)


def log_background_result(future):
    if not future.cancelled() and future.exception():
        log.error("S3 upload failed during cancellation", exc_info=future.exception())


async def store_and_publish(temp, file_id, name, actual, ttl, resources):
    key = uuid.uuid4().hex
    stored_path = str(UPLOAD_DIR / key) if STORAGE_BACKEND == "local" else key
    await Database.pool.execute(
        "INSERT INTO pending_uploads (file_id, path, backend, storage_target) VALUES ($1, $2, $3, $4)",
        file_id, stored_path, STORAGE_BACKEND, STORAGE_TARGET,
    )
    transfer = None
    publishing = False
    try:
        if STORAGE_BACKEND == "local":
            os.replace(temp, stored_path)
        else:
            worker_resources = resources.pop_all()
            try:
                transfer = asyncio.get_running_loop().run_in_executor(
                    None, store_s3, temp, key, worker_resources
                )
            except Exception:
                worker_resources.close()
                raise
            await asyncio.shield(transfer)
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=ttl) if ttl else None
        publishing = True
        result = await Database.pool.execute(
            """WITH ready AS (
                   DELETE FROM pending_uploads WHERE file_id=$1 AND storage_target=$5
                   RETURNING file_id, path, backend, storage_target
               )
               INSERT INTO files (file_id, path, backend, storage_target, name, file_size, expires_at)
               SELECT file_id, path, backend, storage_target, $2, $3, $4 FROM ready""",
            file_id, name, actual, expires_at, STORAGE_TARGET,
        )
        if result != "INSERT 0 1":
            raise RuntimeError("Upload record missing")
    except (Exception, asyncio.CancelledError) as exc:
        if transfer is not None and isinstance(exc, asyncio.CancelledError):
            transfer.add_done_callback(log_background_result)
            if not transfer.done():
                await asyncio.wait({transfer}, timeout=5)
            if not transfer.done():
                log.warning("S3 transfer still running, leaving pending record for recovery")
                raise
        try:
            removed = await discard_pending(file_id)
            if not removed and not isinstance(exc, asyncio.CancelledError):
                if await Database.pool.fetchval(
                    "SELECT EXISTS(SELECT FROM files WHERE file_id=$1 AND path=$2 AND storage_target=$3)",
                    file_id, stored_path, STORAGE_TARGET,
                ):
                    log.warning("Confirmed publication after database error", exc_info=exc)
                    return
        except Exception:
            log.exception("Could not reconcile pending upload")
            if publishing and not isinstance(exc, asyncio.CancelledError):
                raise PublicationUncertain() from exc
        raise


async def process_upload(message, status, client):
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

    if not isinstance(file_size, int) or file_size <= 0:
        await safe_edit(status, "Cannot verify file size. Please resend as a document.", message=message)
        return
    if MAX_FILE_MB is not None and file_size > MAX_FILE_MB * MIB:
        await safe_edit(
            status,
            "❌ **File Too Large**\n\n"
            "Your file exceeds the allowed upload limit.\n\n"
            f"📦 Your file: **{format_file_size(file_size)}**\n"
            f"📏 Maximum size: **{MAX_FILE_MB} MB**",
            message=message,
        )
        return

    ttl = (await get_mode(message.from_user.id))["ttl"]

    await safe_edit(
        status,
        "📥 **Downloading File...**\n\n"
        "Retrieving your file from Telegram."
    )

    file_id = uuid.uuid4().hex
    name = safe_filename(getattr(media, "file_name", None) or "")

    if not name.strip(".") or message.photo:
        name = file_id + (".jpg" if message.photo else ".bin")

    with reserve_space(file_size), ExitStack() as resources:
        directory = TemporaryDirectory(dir=UPLOAD_DIR, prefix=TEMP_PREFIX)
        resources.callback(clean_directory, directory)
        temp = Path(directory.name) / "payload"
        if not await download(client, message, temp, file_size):
            await safe_edit(
                status, "⚠️ **Incomplete Download**\n\n"
                "The file was not downloaded completely. Please try again.", message=message,
            )
            return
        await safe_edit(
            status, "📤 **Processing File...**\n\n"
            "Preparing your file and generating a download link.",
        )
        await store_and_publish(temp, file_id, name, file_size, ttl, resources)

    link = f"{BASE_URL}/file/{file_id}"

    expiration = (
        f"⏳ <b>Expires in:</b> {escape(format_ttl(ttl))}"
        if ttl else
        "♾️ <b>Expiration:</b> Never"
    )

    response = (
        "✅ <b>File Uploaded Successfully!</b>\n\n"
        "Your file is ready to download and share.\n\n"
        f"📄 <b>File:</b> {escape(name)}\n"
        f"📦 <b>Size:</b> {format_file_size(file_size)}\n"
        f"{expiration}\n\n"
        "🔗 <b>Download Link</b>\n"
        f"{escape(link)}\n\n"
        "<i>Anyone with this link can download your file.</i>"
    )

    await deliver_link(message, status, response, link)
