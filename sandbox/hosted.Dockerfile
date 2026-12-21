# A stand-in for the template sandbox at Vercel (ADR 0049), for the tests on local Docker: tests/support/docker_vercel.py.
# docker build -t coding-agent-sandbox-hosted:latest -f sandbox/hosted.Dockerfile sandbox
FROM python:3.15-slim
COPY agent-tools/ /opt/agent-tools/
COPY hosted-setup.sh /root/hosted-setup.sh
RUN bash /root/hosted-setup.sh
