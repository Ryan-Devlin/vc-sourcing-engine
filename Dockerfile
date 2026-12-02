# One image for every service; the start command picks the role.
#
#   web               sh -c 'exec uvicorn web_api:app --host 0.0.0.0 --port ${PORT:-8000}'   (default)
#   intel worker      python -m intel.worker
#   pipeline worker   python continuous_pipeline.py
#   zone worker       python -m zone_universe.worker
#   .AI worker        python -m ai_search.worker
#   founder signals   python founder_signals_worker.py
#   daily digest      python daily_digest.py        (run once a day by the host's scheduler)
#
# Durable data lives in Postgres (set DATABASE_URL). /app/data and /app/logs
# hold caches, status files and downloads; mount a volume there only if you
# want them to survive a redeploy. See docs/DEPLOYMENT.md.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app:/app/ai-domain-search-engine/src:/app/zone-universe/src \
    GLASSWING_RUNTIME_MODE=cloud \
    PORT=8000

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

RUN useradd --create-home --uid 10001 app
COPY --chown=app:app . .
RUN mkdir -p data logs && chown app:app data logs
USER app

EXPOSE 8000
CMD ["sh", "-c", "exec uvicorn web_api:app --host 0.0.0.0 --port ${PORT:-8000}"]
