#!/usr/bin/env bash
# Install/refresh the NATS container for the data platform bus. Idempotent: replaces the
# container, keeps the JetStream data in /var/lib/nats. Run as root. See dataplane/README.md.
set -euo pipefail
IMAGE="nats:2.15.2"
HERE="$(cd "$(dirname "$0")" && pwd)"

install -D -m 0644 "$HERE/nats-server.conf" /etc/nats/nats-server.conf
mkdir -p /var/lib/nats
docker pull "$IMAGE"
docker rm -f nats 2>/dev/null || true
docker run -d --name nats --restart unless-stopped \
  -m 1g --cpus 2 -e GOMEMLIMIT=768MiB \
  --log-opt max-size=50m --log-opt max-file=3 \
  -p 127.0.0.1:4222:4222 -p 127.0.0.1:8222:8222 \
  -v /var/lib/nats:/data \
  -v /etc/nats/nats-server.conf:/etc/nats/nats-server.conf:ro \
  "$IMAGE" -c /etc/nats/nats-server.conf
