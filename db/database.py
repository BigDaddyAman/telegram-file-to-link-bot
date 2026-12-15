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

import hashlib
from pathlib import Path

import asyncpg
from config import DATABASE_URL, STORAGE_BACKEND, AWS_ENDPOINT_URL, AWS_S3_BUCKET_NAME

if not DATABASE_URL:
    raise RuntimeError("❌ DATABASE_URL is required but not set")


CREATE_FILES_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS files (
    file_id TEXT PRIMARY KEY,
    path TEXT NOT NULL,
    name TEXT NOT NULL,
    downloads INTEGER NOT NULL DEFAULT 0,
    file_size BIGINT,
    expires_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

ALTER TABLE files ADD COLUMN IF NOT EXISTS backend TEXT;
UPDATE files SET backend = CASE
    WHEN strpos(path, '/') > 0 OR strpos(path, chr(92)) > 0 THEN 'local'
    ELSE 's3'
END WHERE backend IS NULL;
ALTER TABLE files ADD COLUMN IF NOT EXISTS delete_pending BOOLEAN NOT NULL DEFAULT FALSE;

CREATE TABLE IF NOT EXISTS pending_uploads (
    file_id TEXT PRIMARY KEY,
    path TEXT NOT NULL,
    backend TEXT NOT NULL,
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_files_expires
ON files (expires_at);
"""

CREATE_ADMINS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS admins (
    id SERIAL PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);
"""
CREATE_SETTINGS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

INSERT_DEFAULT_SETTINGS_SQL = """
INSERT INTO settings (key, value) VALUES
  ('default_max_downloads', '0'),
  ('cleanup_enabled', 'true')
ON CONFLICT (key) DO NOTHING;
"""

async def check_storage(conn):
    target = (str(Path("uploads").resolve()) if STORAGE_BACKEND == "local" else
              f"{(AWS_ENDPOINT_URL or '').rstrip('/')}|{AWS_S3_BUCKET_NAME}")
    identity = STORAGE_BACKEND + ":" + hashlib.sha256(target.encode()).hexdigest()
    await conn.execute(
        "INSERT INTO settings (key, value) VALUES ('storage_target', $1) ON CONFLICT DO NOTHING",
        identity,
    )
    previous = await conn.fetchval("SELECT value FROM settings WHERE key='storage_target' FOR UPDATE")
    if await conn.fetchval(
        """SELECT EXISTS(SELECT FROM files WHERE backend <> $1)
               OR EXISTS(SELECT FROM pending_uploads WHERE backend <> $1)""", STORAGE_BACKEND
    ):
        raise RuntimeError("Existing uploads use a different STORAGE_BACKEND. Restore it before startup.")
    if previous != identity:
        if await conn.fetchval("SELECT EXISTS(SELECT FROM files) OR EXISTS(SELECT FROM pending_uploads)"):
            raise RuntimeError("Storage location changed. Restore the original volume path or S3 bucket.")
        await conn.execute("UPDATE settings SET value=$1 WHERE key='storage_target'", identity)


class Database:
    pool: asyncpg.Pool | None = None

    @classmethod
    async def connect(cls):
        cls.pool = await asyncpg.create_pool(
            DATABASE_URL,
            min_size=1,
            max_size=10,
            command_timeout=60,
            server_settings={"timezone": "UTC"},
        )
        await cls._init_schema()
        print("PostgreSQL connected & schema ensured")

    @classmethod
    async def _init_schema(cls):
        async with cls.pool.acquire() as conn, conn.transaction():
            await conn.execute(CREATE_FILES_TABLE_SQL)
            await conn.execute(CREATE_ADMINS_TABLE_SQL)
            await conn.execute(CREATE_SETTINGS_TABLE_SQL)
            await conn.execute(INSERT_DEFAULT_SETTINGS_SQL)
            await check_storage(conn)

    @classmethod
    async def close(cls):
        if cls.pool:
            await cls.pool.close()
            print("PostgreSQL connection closed")
