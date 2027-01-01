![License](https://img.shields.io/badge/license-Apache%202.0-blue.svg)
![Platform](https://img.shields.io/badge/platform-Telegram-blue)
![Python](https://img.shields.io/badge/python-3.14-blue)
![Framework](https://img.shields.io/badge/FastAPI-async-green)
![Deploy](https://img.shields.io/badge/deploy-Railway-purple)
![Docker](https://img.shields.io/badge/docker-supported-blue)

# 📎 Telegram File Link Bot

A self-hosted **Telegram bot** that generates **secure, rate-limited download links** for uploaded files, with **time-based expiration (TTL)**, an **optional admin dashboard**, and **automatic cleanup**.

The project can run **locally**, on a **VPS**, or on any cloud platform.  
For the easiest setup, **Railway is recommended**.

Prefer Rust? The [Rust version of this bot](https://github.com/BigDaddyAman/rust-telegram-file-to-link-bot) runs the core file-sharing features as a standalone binary. The admin dashboard is currently available in this Python version.

---

## 🚀 Deployment (Railway – Recommended)

[![Deploy on Railway](https://railway.com/button.svg)](https://railway.com/deploy/telegram-file-to-link-bot?referralCode=nIQTyp&utm_medium=integration&utm_source=template&utm_campaign=generic)

This repository is designed to be deployed **directly as a Railway template**.

### Why Railway?
- **Free public domain** (`*.railway.app`) included
- **Automatic HTTPS** (no SSL setup needed)
- **One-click PostgreSQL & Redis**
- **Easy environment variable management**
- **No server maintenance** or manual provisioning

### Steps
1. Click **Deploy on Railway**
2. Railway will create a new project from this template
3. Add PostgreSQL and Redis plugins
4. Set the required environment variables
5. Optional: Enable Persistent Storage (Railway Buckets)
6. Deploy

Your bot and download API will be live within minutes.

> You can still deploy this project locally or on any VPS.

---

## ✨ Features

### 🤖 Telegram Bot
- Upload files via Telegram and receive a public download link
- Supports documents, videos, audio, photos, animations, voice, and video notes
- Preserves original file quality
- Optional private bot mode (allowed user IDs)
- Built with [Kurigram](https://github.com/kurigram-org/kurigram), a Pyrogram fork

---

### 🔗 File Links
- Unique file IDs
- Direct downloads via FastAPI
- Correct filenames and headers
- Supports HTTP range requests (206 Partial Content)

---

### ⏳ Expiration (TTL Only)
- Optional expiration per file
- Time-based expiration only (no download limits)
- Unlimited downloads are always allowed
- Files expire automatically when TTL is reached

---

### 🔄 Upload Concurrency Control
- Limits how many file uploads are processed at the same time
- Prevents server overload and Telegram flood limits
- Extra uploads are automatically queued
- Fully configurable via environment variables

---

### ⚙️ Mode System (TTL Control)

TTL is controlled **per user** via Telegram commands.

Examples:
- `/mode ttl 30` → 30 minutes
- `/mode ttl 2h` → 2 hours
- `/mode ttl 1d` → 1 day
- `/mode ttl 0` or `/mode reset` → Never expire

PostgreSQL stores TTL preferences in seconds. Existing Redis preferences migrate when the user next checks their mode or uploads a file.

---

### 📊 Admin Dashboard (Optional)

Enabled only if `ADMIN_ENABLED=true`.

Features:
- Sign in with email and password or set up an authenticator app (TOTP)
- Sign out of all devices from **Settings → Sessions**
- View total files, downloads, and active files
- Search files by name
- Disable files (expire immediately)
- Delete files
- View top downloads, recent uploads, and expiring files
- Light / Dark mode toggle

When enabled, the admin dashboard is available at:

```
https://your-domain.com/admin
```

> If `ADMIN_ENABLED=false`, the admin dashboard routes are not registered and the bot still works normally.

---

## 📸 Screenshots

### Admin Dashboard
![Admin Dashboard](docs/screenshots/admin-dashboard.jpg)

### Telegram Upload
![Telegram Upload](docs/screenshots/telegram-upload.jpg)

---

### 🧹 Automatic Cleanup
- Background task removes expired files
- Cleans database records and Redis cache
- Deletes expired objects from S3-compatible storage automatically
- Failed deletions are retried. Pausing automatic cleanup leaves expired links inaccessible through the bot.
- Disabling a link stops new requests. Active transfers can finish. Signed URLs issued by older releases may work until expiry or object deletion.
- An hourly recovery pass removes unfinished uploads older than 24 hours, including temporary files in app-created `.filelink-*` directories. For S3, also configure a bucket lifecycle rule to abort incomplete multipart uploads if your provider supports it.

---

### 🚦 Rate Limiting
- Global per-IP rate limiting
- Redis-backed
- Proper `Retry-After` headers

Railway deployments use the edge proxy’s `X-Real-IP` header when the connection comes from a private address and includes `X-Railway-Edge`. Keep direct access to the service network restricted to trusted peers. Behind another reverse proxy, set Uvicorn’s `FORWARDED_ALLOW_IPS` to your trusted proxy addresses so clients do not share a single rate limit.

---

## 🗄️ Storage Backends

This project supports **two storage backends**, selectable via environment variables.

### Local Filesystem (default)
- Files are stored in the `uploads/` directory
- Suitable for local development and small deployments
- Files are removed automatically when TTL expires

### S3-Compatible Object Storage (Recommended for Production)
- Files are stored in an S3-compatible bucket
- Supports **Railway Storage Buckets**, AWS S3, Cloudflare R2, and similar services
- The app streams downloads from the private bucket and checks each request, including single byte ranges. Service bandwidth charges can apply.
- On [Railway public networking](https://docs.railway.com/networking/public-networking/specs-and-limits), long transfers may require a client that resumes interrupted downloads.
- Files persist across deployments
- Automatic cleanup when TTL expires

On Railway, S3 credentials are injected automatically when you connect a Storage Bucket.

Enable S3 storage by setting:
```
STORAGE_BACKEND=s3
```

---

### S3-Compatible Storage (Advanced / Non-Railway)

If you are using S3-compatible storage **outside of Railway**
(e.g. AWS S3, Cloudflare R2, MinIO, Backblaze B2),
you must provide the following environment variables:

```env
AWS_ENDPOINT_URL=https://storage.example.com
AWS_S3_BUCKET_NAME=your-bucket-name
AWS_DEFAULT_REGION=auto
AWS_ACCESS_KEY_ID=your-access-key
AWS_SECRET_ACCESS_KEY=your-secret-key
```

---

## 🧱 Tech Stack
- Python **3.14** on Debian Trixie in Docker
- FastAPI
- Kurigram with Kuricrypt and uvloop (Linux and macOS)
- PostgreSQL (asyncpg)
- Redis
- Jinja2
- Vanilla HTML / CSS / JS
- S3-compatible object storage

---

## ⚠️ Database Schema Management

This project automatically creates and maintains its database schema at startup.

Migrations are intentionally omitted to keep the template simple and easy to deploy.  
For larger or multi-tenant deployments, adding a migration system is recommended.

---

## ⚙️ Environment Variables

Create a `.env` file in the project root.
> Tip: Rename `.env.example` to `.env` and fill in your values.

### Telegram Bot
```
API_ID=your_api_id
API_HASH=your_api_hash
BOT_TOKEN=your_bot_token
```

### Upload Concurrency
```
MAX_CONCURRENT_TRANSFERS=3
MAX_PENDING_UPLOADS=6
MIN_FREE_DISK_MB=128
```

The bot accepts up to three active and six waiting uploads by default. Set `MAX_PENDING_UPLOADS=0` to refuse extra uploads immediately. Both storage backends require temporary disk space. Each transfer reserves its declared size and keeps the configured disk margin free. Files without a verifiable positive size are rejected. Omit `MAX_FILE_MB` for no additional per-file limit. Numeric settings must contain whole numbers.

### Database & Cache
```
DATABASE_URL=postgresql://user:password@localhost:5432/filelink
REDIS_URL=redis://localhost:6379
```

### Storage Backend
You can switch between local storage, Railway Buckets, Cloudflare R2, and other S3 providers by updating the bot’s environment variables and redeploying. Keep the same PostgreSQL database and public domain.

**Existing files stay where you uploaded them.** The dashboard, downloads, and cleanup use the currently connected storage location. Links to disconnected files show an offline message. Reconnect the original endpoint and bucket or remount the original volume at the same path to restore unexpired links. Expiration timers keep running while storage is offline. Cleanup resumes when you reconnect it.

On the first upgrade, stop the older bot before starting this version. PostgreSQL assigns existing files and pending uploads to the previously saved storage location. If the database has no saved location, start with the original storage settings so older records can be assigned correctly.

Local filesystem (default):
```
STORAGE_BACKEND=local
```

S3-compatible storage:
```
STORAGE_BACKEND=s3
AWS_S3_ADDRESSING_STYLE=auto
```

To switch buckets, replace the endpoint, bucket name, region, and access keys together. Use the bucket’s API endpoint without the bucket name. Leave the endpoint unset for Amazon S3. The `auto` setting recognizes Railway, R2, and DigitalOcean Spaces. Use `path` for older Railway buckets that require it, or `virtual` for a custom endpoint that uses bucket subdomains.
> If not set, the bot defaults to local filesystem storage.

### Public URL
Local development:
```
BASE_URL=http://localhost:8000
```

Railway:
```
BASE_URL=${RAILWAY_PUBLIC_DOMAIN}
```

Custom domain:
```
BASE_URL=https://files.example.com
```

### Rate Limiting
```
GLOBAL_RATE_LIMIT_REQUESTS=60
GLOBAL_RATE_LIMIT_WINDOW=10
```

### Access Control (Optional)
```
ALLOWED_USER_IDS=123456789
```

### Admin Dashboard (Optional)
```
ADMIN_ENABLED=true
ADMIN_EMAIL=admin@example.com
ADMIN_PASSWORD=
SESSION_SECRET=
ADMIN_TOTP_KEY=
```

Set a unique initial password and generate a session secret with `python -c "import secrets; print(secrets.token_urlsafe(32))"`. If the key is missing, shorter than 32 characters or the old placeholder, the app generates a temporary key and logs a warning. Admins must sign in again after a restart in that case. Admin sessions require HTTPS except on local development URLs.

#### Authenticator app (optional)

Leave `ADMIN_TOTP_KEY` empty if you only want password sign-in. To enable setup, generate a key once with Python.

```cmd
python -c "import base64, secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"
```

Save the output, including the final `=`, as `ADMIN_TOTP_KEY` in Railway Variables or your local `.env`. Keep a backup separate from the database. This key encrypts the authenticator secrets in PostgreSQL. Use a different value for `SESSION_SECRET`.

1. Restart the app and open **Admin → Settings → Security**.
2. Enter your password and select **Set up authenticator**.
3. Scan the QR code in your authenticator app. If you're on the same phone, select **Enter a setup key instead**.
4. Enter the six-digit code and save the ten recovery codes in a password manager. You’ll only see them once.

With one admin account, the sign-in page asks for a **TOTP code**. Enter a fresh six-digit code, or select **Use password instead** to sign in with your email and password. Either method works on its own. This is single-factor sign-in, including for accounts enrolled before this update.

If you lose your phone, sign in with your password. In **Settings → Security**, enter your password and a recovery code, select **Turn off authenticator**, then set it up on your new phone.

If the database contains more than one admin, sign in with email and password first. Enrolled accounts then need an authenticator or recovery code.

#### Sign out of all devices

Use **Sign out** to leave the dashboard on this browser. If you lose a device or leave a session open on a shared computer, go to **Settings → Sessions → Sign out of all devices** and confirm. You’ll need to sign in again on every device, including this one. Other admins stay signed in.

See the [security policy](SECURITY) for details on session cookies, CSRF protection and browser security headers.

---

## ▶️ Running Locally

Activate a fresh Python 3.14 virtual environment first. Kurigram, Pyrofork and Pyrogram all install files under `pyrogram`, so installing them together can break imports.

```
pip install -r requirements.txt
python -m unittest discover -s tests
uvicorn app.main:app --reload --log-level warning
```

---

## 🐳 Running with Docker

Mount a dedicated volume at `/app/uploads` for persistent local files. The default entrypoint starts as root, adjusts ownership and owner permissions on the mount directory only, then runs Uvicorn as UID/GID 10001. Existing files must be readable by that user. For a non-root override, provision a writable mount first.

```
docker build -t telegram-file-link-bot .
docker run -d --env-file .env -v filelink-uploads:/app/uploads -p 8000:8000 telegram-file-link-bot
```

---

## 📜 License

Apache License 2.0
