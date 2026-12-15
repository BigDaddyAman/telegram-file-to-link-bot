FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt && python -m pip check

RUN groupadd --gid 10001 bot && useradd --uid 10001 --gid bot --create-home bot \
    && install -d -o bot -g bot /app/uploads

COPY config.py ./
COPY admin/ admin/
COPY api/ api/
COPY app/ app/
COPY bot/ bot/
COPY cache/ cache/
COPY db/ db/
COPY static/ static/

USER bot
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.getenv('PORT', '8000') + '/health', timeout=3).close()"

CMD ["sh", "-c", "exec python -m uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --log-level info --no-access-log"]
