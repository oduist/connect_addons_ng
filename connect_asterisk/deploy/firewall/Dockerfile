# Build with connect_asterisk/deploy as the build context.
FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends \
    ipset iptables nftables util-linux tini && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY agent/src/connect_asterisk_agent/ami.py firewall/firewall.py firewall/service_acl.py firewall/rules.sh ./
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
HEALTHCHECK --interval=10s --timeout=3s --start-period=15s CMD ["/bin/sh", "/app/rules.sh", "check"]
ENTRYPOINT ["/usr/bin/tini", "--", "/bin/sh", "/app/rules.sh"]
