# Egress proxy for sandboxes that run visitors' code (ADR 0047). It is their only way out: see squid.conf.
FROM python:3.15-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends squid \
    && rm -rf /var/lib/apt/lists/*
COPY squid.conf /etc/squid/squid.conf
COPY allowed-domains.txt /etc/squid/allowed-domains.txt
RUN squid -k parse
USER proxy
EXPOSE 3128
HEALTHCHECK --interval=10s --timeout=3s --retries=6 CMD ["python", "-c", "import socket; socket.create_connection(('127.0.0.1', 3128), 2).close()"]
CMD ["squid", "-N", "-d", "1"]
