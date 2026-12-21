#!/bin/bash
# The tools of ./Dockerfile for hosted sandboxes (ADR 0049). Runs once as root, with agent-tools/ already in /opt: in the
# template sandbox at Vercel (app/sandbox/hosted_template.py) and in hosted.Dockerfile for the tests.
set -euo pipefail
export NODE_VERSION=26.15.1 DEBIAN_FRONTEND=noninteractive

apt-get update -qq
apt-get install -y -qq --no-install-recommends \
  git ripgrep universal-ctags jq curl ca-certificates build-essential unzip procps less libatomic1 \
  util-linux mount xz-utils iproute2 >/dev/null
python3 -m pip install --no-cache-dir --quiet --root-user-action=ignore uv

cd /tmp
name="node-v${NODE_VERSION}-linux-x64"
curl -fsSLO "https://nodejs.org/dist/v${NODE_VERSION}/${name}.tar.xz"
curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/SHASUMS256.txt" | grep " ${name}.tar.xz\$" | sha256sum -c -
tar -xJf "${name}.tar.xz" -C /usr/local --strip-components=1 --no-same-owner
rm "${name}.tar.xz"
command -v corepack >/dev/null || npm install -g --silent corepack
corepack enable

# agent runs the project's code. courier runs only `git push`, so the agent's processes cannot read its token.
useradd --create-home --shell /bin/bash agent
useradd --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin courier
chown -R root:root /opt/agent-tools
chmod 0755 /opt/agent-tools /opt/agent-tools/*.py /opt/agent-tools/*.sh
mkdir -p /workspace /ca
install -d -m 0711 /var/lib/ca
git config --system init.defaultBranch main
git config --system safe.directory '*'
git config --system core.autocrlf false
git config --system advice.detachedHead false

apt-get clean
rm -rf /var/lib/apt/lists/* /usr/share/doc /usr/share/man
echo "sandbox tools are ready"
