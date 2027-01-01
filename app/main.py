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
import asyncio
from fastapi import FastAPI, Request
from fastapi.exceptions import HTTPException
from contextlib import asynccontextmanager, AsyncExitStack, suppress
from cache.redis import redis_client
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import Response

from config import ADMIN_ENABLED, BASE_URL, SESSION_SECRET
from admin.bootstrap import bootstrap_admin
from admin.routes import router as admin_router

from app.state import cleanup_expired_files
from app.security_headers import SecurityHeaders
from api.routes import router as file_router
from bot.bot import create_bot
from db.database import Database

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

templates = Jinja2Templates(
    directory=os.path.join(BASE_DIR, "admin", "templates")
)

class CachedStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope):
        response: Response = await super().get_response(path, scope)
        if response.status_code == 200:
            response.headers["Cache-Control"] = (
                "public, max-age=31536000, immutable"
            )
        return response

@asynccontextmanager
async def lifespan(app):
    async with AsyncExitStack() as stack:
        stack.push_async_callback(redis_client.aclose)
        await redis_client.ping()
        stack.push_async_callback(Database.close)
        await Database.connect()
        if ADMIN_ENABLED:
            await bootstrap_admin()
        tg_client = await create_bot()
        await tg_client.start()
        stack.push_async_callback(tg_client.stop)
        stack.push_async_callback(tg_client.uploads.close)
        workers = tg_client.dispatcher.handler_worker_tasks
        if not any(not task.done() for task in workers):
            raise RuntimeError("No active Telegram update workers")
        logging.getLogger("uvicorn.error").info(
            "Telegram @%s ready with /start, /mode and uploads", tg_client.me.username
        )
        cleanup = asyncio.create_task(cleanup_expired_files())
        try:
            yield
        finally:
            cleanup.cancel()
            with suppress(asyncio.CancelledError):
                await cleanup


class FileLinkApp(FastAPI):
    def build_middleware_stack(self):
        return SecurityHeaders(super().build_middleware_stack())


app = FileLinkApp(title="Telegram File Link Bot", lifespan=lifespan)
app.include_router(file_router)


@app.get("/health")
async def health():
    return {"status": "ok"}


if ADMIN_ENABLED:
    app.add_middleware(
        SessionMiddleware,
        secret_key=SESSION_SECRET,
        same_site="lax",
        https_only=not BASE_URL.startswith(("http://localhost:", "http://127.0.0.1:")),
    )
    app.include_router(admin_router)

app.mount(
    "/static",
    CachedStaticFiles(directory="static"),
    name="static",
)

@app.exception_handler(HTTPException)
async def custom_http_exception_handler(
    request: Request,
    exc: HTTPException,
):
    context = {
        "request": request,
        "title": "Error",
        "icon": "⚠️",
        "message": exc.detail,
        "hint": None,
    }

    if exc.status_code == 404:
        context.update(
            title="File Not Found",
            icon="🔍",
            message="This download link is invalid or no longer available.",
            hint="The file may have expired or been deleted by the owner.",
        )

    elif exc.status_code == 403:
        context.update(
            title="Access Denied",
            icon="⛔",
            message="You are not allowed to access this file.",
        )

    return templates.TemplateResponse(
        request, "error.html",
        context,
        status_code=exc.status_code, headers=exc.headers,
    )
