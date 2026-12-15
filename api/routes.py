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
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from botocore.exceptions import ClientError
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from starlette.background import BackgroundTask

from app.state import s3
from cache.redis import redis_client, limited
from config import GLOBAL_RATE_LIMIT_REQUESTS, GLOBAL_RATE_LIMIT_WINDOW, STORAGE_BACKEND, AWS_S3_BUCKET_NAME
from db.database import Database

router = APIRouter()


async def count_download(ip: str, file_id: str):
    try:
        if await redis_client.set(f"downloaded:{ip}:{file_id}", 1, nx=True, ex=3600):
            await Database.pool.execute(
                "UPDATE files SET downloads = downloads + 1 WHERE file_id=$1", file_id
            )
    except Exception:
        logging.exception("Download statistics unavailable")


@router.get("/file/{file_id}")
async def get_file(file_id: str, request: Request):
    # Uvicorn handles forwarded headers from configured trusted peers.
    ip = request.client.host if request.client else "unknown"
    if await limited(f"rate:global:{ip}", GLOBAL_RATE_LIMIT_REQUESTS, GLOBAL_RATE_LIMIT_WINDOW):
        raise HTTPException(429, "Rate limited", headers={"Retry-After": str(GLOBAL_RATE_LIMIT_WINDOW)})

    row = await Database.pool.fetchrow(
        """SELECT path, name, expires_at FROM files
           WHERE file_id=$1 AND (expires_at IS NULL OR expires_at > NOW())""", file_id
    )
    if not row:
        raise HTTPException(404, "File not found")

    headers = {"Cache-Control": "private, no-store"}
    counter = BackgroundTask(count_download, ip, file_id)
    if STORAGE_BACKEND == "local":
        if not await asyncio.to_thread(Path(row["path"]).is_file):
            raise HTTPException(404, "File missing")
        # Range errors should not count as downloads.
        response = FileResponse(row["path"], filename=row["name"],
                                media_type="application/octet-stream", headers=headers)
        response.background = counter
        return response

    params = {"Bucket": AWS_S3_BUCKET_NAME, "Key": row["path"]}
    try:
        await asyncio.to_thread(s3.head_object, **params)
    except ClientError as exc:
        if exc.response["ResponseMetadata"]["HTTPStatusCode"] == 404:
            raise HTTPException(404, "File missing") from exc
        raise HTTPException(503, "Storage unavailable") from exc

    lifetime = 3600
    if row["expires_at"]:
        remaining = (row["expires_at"] - datetime.now(timezone.utc)).total_seconds()
        lifetime = min(lifetime, int(remaining))
        if lifetime < 1:
            raise HTTPException(404, "File expired")
    params["ResponseContentDisposition"] = "attachment; filename*=UTF-8''" + quote(row["name"], safe="")
    params["ResponseCacheControl"] = "private, no-store"
    url = await asyncio.to_thread(
        s3.generate_presigned_url, "get_object", Params=params, ExpiresIn=lifetime
    )
    return RedirectResponse(url, status_code=302, headers=headers, background=counter)
