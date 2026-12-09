# Backend image: used by the api and worker services (and for backend tests).
FROM python:3.15-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /uvx /bin/

ENV PYTHONUNBUFFERED=1 \
    LITELLM_LOCAL_MODEL_COST_MAP=True \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 app

WORKDIR /app

# Dependencies first (cached layer). Dev tools are included: this image also runs the test suite.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project --all-groups

COPY . .
# /data/uploads belongs to the api user, so a new ca_uploads volume starts writable for it (zip imports).
RUN mkdir -p /data/uploads && chown -R app:app /app /data/uploads

USER app
EXPOSE 8000
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips='*' --no-access-log"]
