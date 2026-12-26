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
import re
from pathlib import Path
from urllib.parse import quote

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from starlette.background import BackgroundTask

from app.client_ip import client_ip
from app.state import s3
from cache.redis import redis_client, limited
from config import GLOBAL_RATE_LIMIT_REQUESTS, GLOBAL_RATE_LIMIT_WINDOW, STORAGE_BACKEND, AWS_S3_BUCKET_NAME
from db.database import STORAGE_TARGET, Database

router = APIRouter()


async def count_download(ip: str, file_id: str):
    try:
        if await redis_client.set(f"downloaded:{ip}:{file_id}", 1, nx=True, ex=3600):
            await Database.pool.execute(
                "UPDATE files SET downloads = downloads + 1 WHERE file_id=$1 AND storage_target=$2",
                file_id, STORAGE_TARGET,
            )
    except Exception:
        logging.exception("Download statistics unavailable")


@router.get("/file/{file_id}")
async def get_file(file_id: str, request: Request):
    ip = client_ip(request)
    if await limited(f"rate:global:{ip}", GLOBAL_RATE_LIMIT_REQUESTS, GLOBAL_RATE_LIMIT_WINDOW):
        raise HTTPException(429, "Rate limited", headers={"Retry-After": str(GLOBAL_RATE_LIMIT_WINDOW)})

    row = await Database.pool.fetchrow(
        """SELECT path, name, storage_target FROM files
           WHERE file_id=$1 AND (expires_at IS NULL OR expires_at > NOW())""", file_id
    )
    if not row:
        raise HTTPException(404, "File not found")
    if row["storage_target"] != STORAGE_TARGET:
        raise HTTPException(503, "This file is offline. Ask the sender to upload it again and share a new link.")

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

    return await bucket_response(row, request, headers, counter)


class BucketResponse(StreamingResponse):
    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            # Also close on client disconnect before the first chunk is sent.
            self.body_stream.close()


async def bucket_response(row, request, headers, counter):
    params = {"Bucket": AWS_S3_BUCKET_NAME, "Key": row["path"]}
    requested = request.headers.get("range", "")
    # S3 supports a single byte range. Fall back to a full response for
    # multipart or conditional requests where the validator is unknown.
    if not request.headers.get("if-range") and re.fullmatch(r"bytes=(?:[0-9]+-[0-9]*|-[0-9]+)", requested):
        params["Range"] = requested
    try:
        obj = await asyncio.to_thread(s3.get_object, **params)
    except ClientError as exc:
        status = exc.response["ResponseMetadata"]["HTTPStatusCode"]
        if status == 404:
            raise HTTPException(404, "File missing") from exc
        if status == 416:
            raise HTTPException(416, "Range not satisfiable") from exc
        raise HTTPException(503, "Storage unavailable") from exc
    except BotoCoreError as exc:
        raise HTTPException(503, "Storage unavailable") from exc

    headers["Content-Disposition"] = "attachment; filename*=UTF-8''" + quote(row["name"], safe="")
    headers["Accept-Ranges"] = "bytes"
    headers["Content-Length"] = str(obj["ContentLength"])
    if "ContentRange" in obj:
        headers["Content-Range"] = obj["ContentRange"]
    response = BucketResponse(
        obj["Body"].iter_chunks(chunk_size=256 * 1024),
        media_type="application/octet-stream", headers=headers,
        status_code=206 if "ContentRange" in obj else 200, background=counter,
    )
    response.body_stream = obj["Body"]
    return response
