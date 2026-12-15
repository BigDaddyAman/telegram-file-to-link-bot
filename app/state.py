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
import logging
import time
from pathlib import Path

import boto3
from redis.exceptions import RedisError

from admin.settings_store import get_setting
from cache.redis import redis_client
from config import STORAGE_BACKEND, AWS_ENDPOINT_URL, AWS_S3_BUCKET_NAME, AWS_DEFAULT_REGION
from db.database import Database

log = logging.getLogger(__name__)
TEMP_PREFIX = ".filelink-"
UPLOAD_DIR = Path("uploads").resolve()
s3 = None
if STORAGE_BACKEND == "s3":
    s3 = boto3.client("s3", endpoint_url=AWS_ENDPOINT_URL, region_name=AWS_DEFAULT_REGION)


def remove_object(path: str):
    if STORAGE_BACKEND == "local":
        target = Path(path)
        if target.parent.resolve() != UPLOAD_DIR:
            raise ValueError("Unexpected local storage path")
        target.unlink(missing_ok=True)
    else:
        if Path(path).name != path:
            raise ValueError("Unexpected bucket key")
        s3.delete_object(Bucket=AWS_S3_BUCKET_NAME, Key=path)


async def purge(file_id: str, path: str):
    await asyncio.to_thread(remove_object, path)
    await Database.pool.execute(
        "DELETE FROM files WHERE file_id=$1 AND path=$2 AND expires_at <= NOW()",
        file_id, path,
    )
    try:
        await redis_client.delete(f"file:{file_id}")
    except RedisError:
        log.warning("Could not clear obsolete file cache for %s", file_id)


async def cleanup_once():
    enabled = await get_setting("cleanup_enabled", "true") == "true"
    rows = await Database.pool.fetch(
        """SELECT file_id, path FROM files
           WHERE expires_at <= NOW() AND ($1 OR delete_pending)""", enabled
    )
    for row in rows:
        try:
            await purge(row["file_id"], row["path"])
        except Exception:
            log.exception("Will retry deletion of %s", row["file_id"])


def clean_temp_files():
    cutoff = time.time() - 86400
    for folder in UPLOAD_DIR.glob(f"{TEMP_PREFIX}*"):
        try:
            if folder.is_symlink() or not folder.is_dir() or folder.stat().st_mtime >= cutoff:
                continue
            files = list(folder.iterdir())
            if any(f.name not in {"payload", "payload.temp"} or f.stat().st_mtime >= cutoff
                   for f in files):
                continue
            for f in files:
                f.unlink(missing_ok=True)
            folder.rmdir()
        except OSError:
            log.exception("Could not clean temporary upload directory")


async def discard_pending(file_id: str) -> bool:
    async with Database.pool.acquire() as conn, conn.transaction():
        path = await conn.fetchval(
            "DELETE FROM pending_uploads WHERE file_id=$1 AND backend=$2 RETURNING path",
            file_id, STORAGE_BACKEND,
        )
        if path is None:
            return False
        await asyncio.to_thread(remove_object, path)
        return True


async def recover_uploads():
    await asyncio.to_thread(clean_temp_files)
    rows = await Database.pool.fetch(
        """SELECT file_id FROM pending_uploads
           WHERE backend=$1 AND started_at < NOW() - INTERVAL '1 day'""",
        STORAGE_BACKEND,
    )
    for row in rows:
        try:
            await discard_pending(row["file_id"])
        except Exception:
            log.exception("Could not recover interrupted upload %s", row["file_id"])


async def cleanup_expired_files():
    next_recovery = 0
    while True:
        try:
            await cleanup_once()
            if time.monotonic() >= next_recovery:
                await recover_uploads()
                next_recovery = time.monotonic() + 3600
        except Exception:
            log.exception("Cleanup failed")
        await asyncio.sleep(30)
