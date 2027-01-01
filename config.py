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

import os
import logging
import secrets
from urllib.parse import urlsplit
from dotenv import load_dotenv

load_dotenv(encoding="utf-8-sig")


def str2bool(v):
    return str(v).lower() in ("1", "true", "yes", "on")


def env_int(name: str, default=None):
    try:
        value = os.getenv(name)
        return int(value) if value is not None else default
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer") from exc


def require(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"{name} is required")
    return value

def normalize_base_url(value: str | None) -> str:
    if not value:
        return "http://localhost:8000"
    if value.startswith("http://") or value.startswith("https://"):
        return value
    return f"https://{value}"

API_ID = int(require("API_ID"))
API_HASH = require("API_HASH")
BOT_TOKEN = require("BOT_TOKEN")

BASE_URL = normalize_base_url(os.getenv("BASE_URL")).rstrip("/")
DATABASE_URL = require("DATABASE_URL")
REDIS_URL = require("REDIS_URL")

GLOBAL_RATE_LIMIT_REQUESTS = env_int("GLOBAL_RATE_LIMIT_REQUESTS", 60)
GLOBAL_RATE_LIMIT_WINDOW = env_int("GLOBAL_RATE_LIMIT_WINDOW", 10)

ALLOWED_USER_IDS = (
    list(map(int, os.getenv("ALLOWED_USER_IDS").split(",")))
    if os.getenv("ALLOWED_USER_IDS")
    else None
)

ADMIN_ENABLED = str2bool(os.getenv("ADMIN_ENABLED", "false"))

MAX_FILE_MB = env_int("MAX_FILE_MB", None)

MAX_CONCURRENT_TRANSFERS = env_int("MAX_CONCURRENT_TRANSFERS", 3)

MAX_PENDING_UPLOADS = env_int("MAX_PENDING_UPLOADS", 6)
MIN_FREE_DISK_MB = env_int("MIN_FREE_DISK_MB", 128)

STORAGE_BACKEND = os.getenv("STORAGE_BACKEND", "local")

AWS_ENDPOINT_URL = os.getenv("AWS_ENDPOINT_URL") or None
AWS_S3_BUCKET_NAME = os.getenv("AWS_S3_BUCKET_NAME")
AWS_DEFAULT_REGION = os.getenv("AWS_DEFAULT_REGION") or "auto"
AWS_S3_ADDRESSING_STYLE = os.getenv("AWS_S3_ADDRESSING_STYLE") or "auto"

if STORAGE_BACKEND not in {"local", "s3"}:
    raise RuntimeError("STORAGE_BACKEND must be local or s3")
if STORAGE_BACKEND == "s3":
    bucket = require("AWS_S3_BUCKET_NAME")
    if AWS_S3_ADDRESSING_STYLE not in {"auto", "virtual", "path"}:
        raise RuntimeError("AWS_S3_ADDRESSING_STYLE must be auto, virtual or path")
    if AWS_ENDPOINT_URL and AWS_S3_ADDRESSING_STYLE == "auto":
        host = (urlsplit(AWS_ENDPOINT_URL).hostname or "").rstrip(".")
        aws = host.startswith(("s3.", "s3-")) and host.endswith((".amazonaws.com", ".amazonaws.com.cn"))
        virtual = aws or host.endswith((".storageapi.dev", ".r2.cloudflarestorage.com", ".digitaloceanspaces.com"))
        AWS_S3_ADDRESSING_STYLE = "virtual" if virtual and "." not in bucket else "path"
if MAX_CONCURRENT_TRANSFERS < 1 or GLOBAL_RATE_LIMIT_WINDOW < 1:
    raise RuntimeError("Transfer count and rate limit window must be positive")
if min(MAX_PENDING_UPLOADS, MIN_FREE_DISK_MB, GLOBAL_RATE_LIMIT_REQUESTS) < 0:
    raise RuntimeError("Queue capacity, disk reserve and request limits cannot be negative")
if MAX_FILE_MB is not None and MAX_FILE_MB <= 0:
    raise RuntimeError("MAX_FILE_MB must be positive or unset")


def session_key(value: str | None) -> str:
    if value and len(value.strip()) >= 32 and value.strip() != "change-this-to-a-long-random-string":
        return value
    logging.warning(
        "Using a temporary admin session key. Set a random SESSION_SECRET of at least "
        "32 characters to keep sessions valid across restarts."
    )
    return secrets.token_urlsafe(32)


SESSION_SECRET = session_key(os.getenv("SESSION_SECRET")) if ADMIN_ENABLED else None
ADMIN_TOTP_KEY = os.getenv("ADMIN_TOTP_KEY")
