# The sandbox image for E2B (ADR 0048): the same tools as ./Dockerfile. E2B builds single-stage files only, so Node.js
# comes from nodejs.org, checked against its published sums. Build it with: python -m app.sandbox.hosted_template
FROM python:3.15-slim

ENV NODE_VERSION=26.15.1

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        git ripgrep universal-ctags jq curl ca-certificates build-essential unzip procps less libatomic1 \
        util-linux mount xz-utils \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv

RUN cd /tmp && name="node-v${NODE_VERSION}-linux-x64" \
    && curl -fsSLO "https://nodejs.org/dist/v${NODE_VERSION}/${name}.tar.xz" \
    && curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/SHASUMS256.txt" | grep " ${name}.tar.xz\$" | sha256sum -c - \
    && tar -xJf "${name}.tar.xz" -C /usr/local --strip-components=1 --no-same-owner \
    && rm "${name}.tar.xz" \
    && if ! command -v corepack >/dev/null; then npm install -g corepack; fi \
    && corepack enable

COPY agent-tools/ /opt/agent-tools/
# agent runs the project's code. courier runs only `git push`, so the agent's processes cannot read its token.
RUN chmod 0755 /opt/agent-tools /opt/agent-tools/*.py /opt/agent-tools/*.sh \
    && useradd --create-home --shell /bin/bash agent \
    && useradd --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin courier \
    && mkdir -p /workspace && chown agent:agent /workspace \
    && install -d -m 0711 /var/lib/ca && install -d -m 0700 -o agent -g agent /var/lib/ca/up \
    && git config --system init.defaultBranch main \
    && git config --system safe.directory '*' \
    && git config --system core.autocrlf false \
    && git config --system advice.detachedHead false
