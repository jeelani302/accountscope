# Multi-stage: dependencies are installed once into a virtualenv and copied into
# a clean runtime image, so build tools never ship to production.
FROM python:3.12-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Copy only what the install needs first, so the dependency layer is cached
# across source changes.
COPY pyproject.toml README.md ./
COPY src/ ./src/
RUN pip install --upgrade pip && pip install .


FROM python:3.12-slim AS runtime

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    ACCOUNTSCOPE_ENV=docker \
    DATABASE_PATH=/data/accountscope.db \
    CSV_SHEETS_DIR=/data/sheets

# curl is used by the container healthcheck below.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /opt/venv /opt/venv

# Run as a non-root user; /data is a volume so the database survives restarts.
RUN useradd --create-home --uid 1000 accountscope \
    && mkdir -p /data \
    && chown -R accountscope:accountscope /data
USER accountscope

WORKDIR /app
COPY --chown=accountscope:accountscope src/ ./src/
COPY --chown=accountscope:accountscope pyproject.toml README.md ./

VOLUME ["/data"]
EXPOSE 8000 8501

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -fsS http://localhost:8000/health/live || exit 1

# Overridden by the dashboard service in docker-compose.yml.
CMD ["uvicorn", "accountscope.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
