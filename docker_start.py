"""Prepare the mounted data directory before running the application as bot."""

import os
import sys


def main():
    if os.geteuid() == 0:
        # Mounted volumes hide the ownership set during the image build.
        fd = os.open("/app/uploads", os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fchown(fd, 10001, 10001)
            os.fchmod(fd, (os.fstat(fd).st_mode & 0o777) | 0o700)
        finally:
            os.close(fd)
        os.setgroups([])
        os.setgid(10001)
        os.setuid(10001)
        os.environ["HOME"] = "/home/bot"

    os.execv(sys.executable, [
        sys.executable, "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0",
        "--port", os.getenv("PORT") or "8000", "--workers", "1",
        "--log-level", "info", "--no-access-log",
    ])


if __name__ == "__main__":
    main()
