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
import secrets
import time

from fastapi import APIRouter, Request, Depends, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from passlib.hash import argon2

from app.client_ip import client_ip
from app.state import purge
from cache.redis import limited
from db.database import STORAGE_TARGET, Database
from admin.settings_store import get_setting, set_setting
from admin.auth import admin_required
from admin import totp
from config import ADMIN_TOTP_KEY

async def protect_admin_forms(request: Request):
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        if "csrf" not in request.session:
            request.session["csrf"] = secrets.token_urlsafe()
        return

    expected = request.session.get("csrf")
    async with request.form() as form:
        tokens = form.getlist("csrf")
    token = tokens[0] if len(tokens) == 1 else None
    if not expected or not isinstance(token, str) or not token.isascii() or not secrets.compare_digest(expected, token):
        raise HTTPException(403, "Invalid form token. Refresh the page and try again.")


router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(protect_admin_forms)])
templates = Jinja2Templates(directory="admin/templates")


def security_page(request, view, status=200, **context):
    return templates.TemplateResponse(
        request, "security.html", {"view": view, **context},
        status_code=status, headers={"Cache-Control": "no-store"},
    )


def sign_in(request, admin_id, version):
    request.session.clear()
    request.session.update(admin_id=admin_id, auth_version=version, csrf=secrets.token_urlsafe())


@router.get("")
async def admin_root():
    return RedirectResponse("/admin/", status_code=302)

async def single_authenticator():
    if not ADMIN_TOTP_KEY:
        return None
    return await Database.pool.fetchrow(
        """SELECT id, auth_version, totp_secret FROM admins
           WHERE totp_secret IS NOT NULL AND (SELECT count(*) FROM admins)=1"""
    )


def login_form(request, *, authenticator=False, has_authenticator=False, error=None, status=200):
    return templates.TemplateResponse(
        request, "login.html", {"authenticator": authenticator, "has_authenticator": has_authenticator,
                                "error": error},
        status_code=status, headers={"Cache-Control": "no-store"},
    )


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, method: str = ""):
    enabled = bool(await single_authenticator())
    return login_form(request, authenticator=method != "password" and enabled, has_authenticator=enabled)


@router.post("/login/totp")
async def login_totp(request: Request, code: str = Form(...)):
    admin = await single_authenticator()
    if not admin:
        return RedirectResponse("/admin/login", status_code=303)
    if (await limited(f"rate:admin:code:ip:{client_ip(request)}", 5, 300)
            or await limited(f"rate:admin:code:account:{admin['id']}", 5, 300)
            or await limited(f"rate:admin:code:daily:{admin['id']}", 30, 86400)):
        return login_form(request, authenticator=True, status=429,
                          error="Too many attempts. Use your password or try again later.")
    if not await totp.consume_factor(admin, code, login=True):
        return login_form(request, authenticator=True, status=401,
                          error="Invalid or already used code. Wait for the next code and try again.")
    sign_in(request, admin["id"], admin["auth_version"])
    return RedirectResponse("/admin/", status_code=303)

@router.post("/login")
async def login(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
):
    ip = client_ip(request)
    if await limited(f"rate:admin:{ip}", 10, 60):
        raise HTTPException(429, "Too many login attempts", headers={"Retry-After": "60"})
    admin = await Database.pool.fetchrow(
        """SELECT id, password_hash, auth_version,
                  totp_secret IS NOT NULL AND (SELECT count(*) FROM admins)>1 AS require_factor
           FROM admins WHERE email=$1""",
        email,
    )

    if not admin or not await asyncio.to_thread(argon2.verify, password, admin["password_hash"]):
        return login_form(request, has_authenticator=bool(await single_authenticator()),
                          error="Invalid credentials", status=401)

    if admin["require_factor"]:
        request.session.clear()
        request.session.update(pending_id=admin["id"], pending_version=admin["auth_version"],
                               deadline=time.time() + 300, csrf=secrets.token_urlsafe())
        return security_page(request, "verify")
    sign_in(request, admin["id"], admin["auth_version"])
    return RedirectResponse("/admin/", status_code=303)


@router.post("/verify")
async def verify(request: Request, code: str = Form(...)):
    session = request.session
    if not session.get("pending_id") or session.get("deadline", 0) <= time.time():
        return RedirectResponse("/admin/login", status_code=303)
    await totp.throttle(session["pending_id"], "login")
    admin = await Database.pool.fetchrow(
        """SELECT id, auth_version, totp_secret FROM admins
           WHERE id=$1 AND auth_version=$2 AND totp_secret IS NOT NULL""",
        session["pending_id"], session["pending_version"],
    )
    if not admin:
        return RedirectResponse("/admin/login", status_code=303)
    factor = await totp.consume_factor(admin, code)
    if not factor:
        return security_page(request, "verify", 401, error="Invalid or already used code. Try a new code.")
    sign_in(request, admin["id"], admin["auth_version"])
    if factor == "recovery":
        session["recovered_until"] = time.time() + 300
        return RedirectResponse("/admin/settings", status_code=303)
    return RedirectResponse("/admin/", status_code=303)


@router.post("/security")
async def security(request: Request, action: str = Form(...),
                   password: str = Form(""), code: str = Form(""), auth=Depends(admin_required)):
    if isinstance(auth, RedirectResponse):
        return auth
    session = request.session
    admin_id = session["admin_id"]
    await totp.throttle(admin_id, "settings")
    admin = await Database.pool.fetchrow(
        """SELECT id, email, password_hash, totp_secret, auth_version FROM admins
           WHERE id=$1 AND auth_version=$2""", admin_id, session.get("auth_version", 0),
    )
    if not admin:
        raise HTTPException(403, "Sign in again.")
    version = admin["auth_version"]
    if action == "confirm" and not admin["totp_secret"] and session.get("setup"):
        token = session["setup"]
        secret = totp.decrypt_secret(token, ttl=600)
        step = totp.matching_step(secret, code.strip())
        if step is None:
            return security_page(request, "confirm", 400, error="Invalid code. Check your device clock and retry.")
    else:
        if not password or not await asyncio.to_thread(argon2.verify, password, admin["password_hash"]):
            raise HTTPException(401, "Incorrect password. Return to Settings to try again.")
        if action == "start" and not admin["totp_secret"]:
            key = totp.cipher()
            secret, qr = await asyncio.to_thread(totp.enrollment, admin["email"])
            session["setup"] = key.encrypt(secret.encode()).decode()
            return security_page(request, "confirm", qr=qr, secret=secret)
        if action not in ("disable", "regenerate") or not admin["totp_secret"]:
            raise HTTPException(400, "Start again from Settings.")
        if session.get("recovered_until", 0) <= time.time() and not await totp.consume_factor(admin, code):
            raise HTTPException(401, "Invalid or used code. Return to Settings and use a new code.")
        token = admin["totp_secret"] if action == "regenerate" else None
        step = None

    codes = totp.recovery_codes() if token else []
    updated = await Database.pool.fetchval(
        """UPDATE admins SET totp_secret=$3, recovery_hashes=$4, auth_version=auth_version+1,
           totp_last_step=CASE WHEN $3::text IS NULL THEN NULL ELSE COALESCE($5, totp_last_step) END
           WHERE id=$1 AND auth_version=$2 RETURNING auth_version""",
        admin_id, version, token, [totp.recovery_hash(c) for c in codes], step,
    )
    if updated is None:
        raise HTTPException(409, "Security settings changed. Sign in again.")
    sign_in(request, admin_id, updated)
    if codes:
        return security_page(request, "codes", codes=codes)
    return RedirectResponse("/admin/settings", status_code=303)


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(
    request: Request,
    auth=Depends(admin_required),
):
    if isinstance(auth, RedirectResponse):
        return auth

    stats = await Database.pool.fetchrow("""
        SELECT
          COALESCE(SUM(file_size), 0) AS used_bytes,
          COUNT(*) AS total_files,
          COALESCE(MAX(file_size), 0) AS largest_file
        FROM files WHERE storage_target=$1
    """, STORAGE_TARGET)

    cleanup = await get_setting("cleanup_enabled", "true")
    security_state = await Database.pool.fetchrow(
        """SELECT totp_secret IS NOT NULL AS enabled, cardinality(recovery_hashes) AS remaining,
                  (SELECT count(*) FROM admins)=1 AS single_admin
           FROM admins WHERE id=$1""", request.session["admin_id"],
    )

    return templates.TemplateResponse(
        request,
        "settings.html",
        {
            "request": request,
            "used_bytes": stats["used_bytes"],
            "total_files": stats["total_files"],
            "largest_file": stats["largest_file"],
            "cleanup_enabled": cleanup == "true",
            "security": security_state,
            "configured": bool(ADMIN_TOTP_KEY),
            "recovered": request.session.get("recovered_until", 0) > time.time(),
        },
        headers={"Cache-Control": "no-store"},
    )

@router.post("/settings/save")
async def save_settings(
    cleanup_enabled: bool = Form(False),
    auth=Depends(admin_required),
):
    if isinstance(auth, RedirectResponse):
        return auth

    await set_setting("cleanup_enabled", "true" if cleanup_enabled else "false")
    return RedirectResponse("/admin/settings", status_code=303)

@router.post("/logout")
async def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/admin/login", status_code=303)


@router.post("/logout-all")
async def logout_all(request: Request, auth=Depends(admin_required)):
    if isinstance(auth, RedirectResponse):
        return auth

    await Database.pool.execute(
        "UPDATE admins SET auth_version=auth_version+1 WHERE id=$1 AND auth_version=$2",
        request.session["admin_id"], request.session.get("auth_version", 0),
    )
    request.session.clear()
    return RedirectResponse("/admin/login", status_code=303)


@router.get("/", response_class=HTMLResponse)
async def dashboard(
    request: Request,
    q: str | None = None,
    auth=Depends(admin_required),
):
    if isinstance(auth, RedirectResponse):
        return auth

    stats = await Database.pool.fetchrow("""
        SELECT
          COUNT(*) AS total_files,
          COALESCE(SUM(downloads), 0) AS total_downloads,
          COUNT(*) FILTER (
            WHERE expires_at IS NULL OR expires_at > NOW()
          ) AS active_files
        FROM files WHERE storage_target=$1
    """, STORAGE_TARGET)

    files = await Database.pool.fetch("""
        SELECT file_id, name, downloads, expires_at, expires_at <= NOW() AS expired
        FROM files
        WHERE name ILIKE $1 AND storage_target=$2
        ORDER BY downloads DESC
        LIMIT 50
    """, f"%{q or ''}%", STORAGE_TARGET)

    top_files = await Database.pool.fetch("""
        SELECT name, downloads
        FROM files WHERE storage_target=$1
        ORDER BY downloads DESC
        LIMIT 5
    """, STORAGE_TARGET)

    recent_files = await Database.pool.fetch("""
        SELECT name, created_at
        FROM files WHERE storage_target=$1
        ORDER BY created_at DESC
        LIMIT 5
    """, STORAGE_TARGET)

    expiring_files = await Database.pool.fetch("""
        SELECT name, expires_at
        FROM files
        WHERE storage_target=$1 AND expires_at IS NOT NULL
          AND expires_at > NOW()
        ORDER BY expires_at ASC
        LIMIT 5
    """, STORAGE_TARGET)

    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {
            "request": request,
            "stats": stats,
            "files": files,
            "top_files": top_files,
            "recent_files": recent_files,
            "expiring_files": expiring_files,
            "query": q or "",
        },
    )

@router.post("/file/{file_id}/delete")
async def delete_file(file_id: str, auth=Depends(admin_required)):
    if isinstance(auth, RedirectResponse):
        return auth

    row = await Database.pool.fetchrow(
        "UPDATE files SET expires_at=NOW(), delete_pending=TRUE WHERE file_id=$1 AND storage_target=$2 RETURNING path",
        file_id, STORAGE_TARGET,
    )
    if row:
        try:
            await purge(file_id, row["path"])
        except Exception as exc:
            logging.exception("Admin deletion pending")
            raise HTTPException(503, "Link disabled. Storage deletion will be retried.") from exc

    return RedirectResponse("/admin/", status_code=303)


@router.post("/file/{file_id}/disable")
async def disable_file(file_id: str, auth=Depends(admin_required)):
    if isinstance(auth, RedirectResponse):
        return auth

    await Database.pool.execute(
        "UPDATE files SET expires_at = NOW() WHERE file_id=$1 AND storage_target=$2",
        file_id, STORAGE_TARGET,
    )

    return RedirectResponse("/admin/", status_code=303)


