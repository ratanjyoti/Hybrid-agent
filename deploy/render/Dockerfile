# The whole public site in one free Render web service (ADR 0048): Caddy on $PORT, and behind it the Next.js server, the
# API with the worker inside, and a small Redis. The agent's commands run at Vercel, the database is outside.
# Build from the project root: docker build -f deploy/render/Dockerfile .
FROM node:26-slim AS web
ENV NEXT_TELEMETRY_DISABLED=1
WORKDIR /app
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ .
ARG NEXT_PUBLIC_APP_NAME="Coding Agent"
ENV NEXT_PUBLIC_APP_NAME=${NEXT_PUBLIC_APP_NAME}
RUN npm run build

FROM caddy:2 AS caddy

FROM python:3.15-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /bin/
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    LITELLM_LOCAL_MODEL_COST_MAP=True \
    NEXT_TELEMETRY_DISABLED=1 \
    UV_NO_CACHE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH
# libatomic1 and libstdc++6: the Node.js binary needs them.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates libatomic1 libstdc++6 redis-server \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 app

WORKDIR /app
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-install-project --no-default-groups
COPY backend/ .
COPY evals /evals
# The base image has no compiled Python files, and the app cannot write them: without this every start compiles the
# standard library and the app again, which takes long on a tenth of a CPU.
RUN python -m compileall -q --invalidation-mode unchecked-hash -x '/(test|tests|idlelib)/' /usr/local/lib/python3.15 /app/app /app/alembic

COPY --from=caddy /usr/bin/caddy /usr/local/bin/caddy
COPY --from=web /usr/local/bin/node /usr/local/bin/node
COPY --from=web --chown=app:app /app/.next/standalone /web
COPY --from=web --chown=app:app /app/.next/static /web/.next/static
COPY --from=web --chown=app:app /app/public /web/public
COPY deploy/render/Caddyfile /etc/caddy/Caddyfile
COPY deploy/render/start.sh /start.sh
RUN mkdir -p /data/uploads && chown app:app /data/uploads && caddy validate --config /etc/caddy/Caddyfile

USER app
ENV PORT=10000
EXPOSE 10000
CMD ["bash", "/start.sh"]
