# Sandbox image: one container per session runs the agent's commands (plan section 6).
# Debian slim + git, ripgrep, universal-ctags, jq, build tools, Python (pip, uv), Node.js LTS (npm, corepack).
FROM node:26-slim AS node

FROM python:3.15-slim

ENV DEBIAN_FRONTEND=noninteractive \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_ROOT_USER_ACTION=ignore \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    NPM_CONFIG_UPDATE_NOTIFIER=false \
    NPM_CONFIG_FUND=false \
    NPM_CONFIG_AUDIT=false

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        git ripgrep universal-ctags jq curl ca-certificates build-essential unzip procps less libatomic1 \
    && rm -rf /var/lib/apt/lists/* \
    && pip install uv

# Node.js LTS from the official image (Node 25+ no longer bundles corepack: install it when missing).
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && if [ -d /usr/local/lib/node_modules/corepack ]; then \
         ln -s ../lib/node_modules/corepack/dist/corepack.js /usr/local/bin/corepack; \
       else npm install -g corepack; fi \
    && corepack enable

COPY agent-tools/ /opt/agent-tools/
RUN chmod 0755 /opt/agent-tools/*.py /opt/agent-tools/*.sh \
    && useradd --create-home --uid 1000 --shell /bin/bash agent \
    && mkdir -p /workspace && chown agent:agent /workspace \
    && git config --system init.defaultBranch main \
    && git config --system safe.directory '*' \
    && git config --system core.autocrlf false \
    && git config --system advice.detachedHead false

USER agent
WORKDIR /workspace
# Installs with `pip install --user` and per-project tools land in the agent's home.
ENV PATH=/home/agent/.local/bin:$PATH
CMD ["sleep", "infinity"]
