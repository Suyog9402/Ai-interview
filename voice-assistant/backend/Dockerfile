FROM python:3.11-slim

WORKDIR /repo/voice-assistant/backend

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc libpq-dev \
    && rm -rf /var/lib/apt/lists/*

COPY voice-assistant/backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY alembic /repo/alembic
COPY voice-assistant/backend /repo/voice-assistant/backend

RUN chmod +x /repo/voice-assistant/backend/start.sh \
    && addgroup --system --gid 1001 appgroup \
    && adduser --system --uid 1001 --ingroup appgroup appuser \
    && mkdir -p /repo/voice-assistant/backend/storage /repo/voice-assistant/backend/uploads /repo/voice-assistant/backend/db/vector_store \
    && chown -R appuser:appgroup /repo

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8000\")}/health', timeout=3)" || exit 1

CMD ["./start.sh"]
