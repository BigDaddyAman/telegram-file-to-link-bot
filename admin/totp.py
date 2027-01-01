import base64
import hashlib
import secrets
import time

import pyotp
import qrcode
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from qrcode.image.svg import SvgPathFillImage

from cache.redis import limited
from config import ADMIN_TOTP_KEY
from db.database import Database


def cipher():
    try:
        return Fernet(ADMIN_TOTP_KEY or "")
    except ValueError:
        raise HTTPException(503, "Configure a valid ADMIN_TOTP_KEY to use an authenticator.") from None


def decrypt_secret(token, ttl=None):
    try:
        return cipher().decrypt(token, ttl=ttl).decode()
    except InvalidToken:
        if ttl:
            raise HTTPException(400, "Setup expired. Start again from Settings.") from None
        raise HTTPException(503, "Authenticator unavailable. Use a recovery code.") from None


def enrollment(email):
    secret = pyotp.random_base32()
    uri = pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name="Telegram File Link")
    image = qrcode.make(uri, image_factory=SvgPathFillImage)
    qr = base64.b64encode(image.to_string()).decode()
    return secret, qr


def matching_step(secret, code, *, current_only=False):
    if len(code) != 6 or not code.isascii() or not code.isdigit():
        return None
    otp = pyotp.TOTP(secret)
    now = int(time.time()) // otp.interval
    for step in ((now,) if current_only else (now, now - 1, now + 1)):
        if otp.verify(code, for_time=step * otp.interval):
            return step
    return None


def recovery_hash(code):
    return hashlib.sha256(code.replace("-", "").strip().lower().encode()).hexdigest()


def recovery_codes():
    return ["-".join(secrets.token_hex(2) for _ in range(5)) for _ in range(10)]


async def throttle(admin_id, purpose):
    if await limited(f"rate:admin:factor:{purpose}:{admin_id}", 5, 300):
        raise HTTPException(429, "Too many attempts. Try again in five minutes.")


async def consume_factor(admin, code, *, login=False):
    code = code.strip()
    if len(code) == 6:
        step = matching_step(decrypt_secret(admin["totp_secret"]), code, current_only=login)
        if step is None:
            return None
        used = await Database.pool.fetchval(
            """UPDATE admins SET totp_last_step=$3 WHERE id=$1 AND auth_version=$2
               AND (totp_last_step IS NULL OR totp_last_step < $3) RETURNING id""",
            admin["id"], admin["auth_version"], step,
        )
        return "totp" if used else None
    if login:
        return None
    used = await Database.pool.fetchval(
        """UPDATE admins SET recovery_hashes=array_remove(recovery_hashes, $3)
           WHERE id=$1 AND auth_version=$2 AND $3=ANY(recovery_hashes) RETURNING id""",
        admin["id"], admin["auth_version"], recovery_hash(code),
    )
    return "recovery" if used else None
