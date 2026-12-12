FROM python:3.13-slim AS builder

WORKDIR /build

RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc \
    && rm -rf /var/lib/apt/lists/*

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

FROM python:3.13-slim AS runner

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATABASE_URL=sqlite:////data/metrics.db \
    COLLECT_INTERVAL_SECONDS=60 \
    AI_INTERVAL_SECONDS=300 \
    AI_ANALYSIS_WINDOW=10 \
    AI_MODEL=gemini-2.0-flash

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv

RUN groupadd --system monitor \
    && useradd --system --gid monitor --create-home monitor \
    && mkdir -p /data \
    && chown -R monitor:monitor /app /data

COPY --chown=monitor:monitor app/ ./app/
COPY --chown=monitor:monitor alembic/ ./alembic/
COPY --chown=monitor:monitor alembic.ini ./alembic.ini

USER monitor

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import httpx; httpx.get('http://localhost:8000/readyz').raise_for_status()"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
