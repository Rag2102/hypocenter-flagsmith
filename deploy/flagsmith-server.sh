#!/bin/bash
# The live Flagsmith demo on one server (what runs at https://3-7-198-198.sslip.io): self-hosted Flagsmith,
# Hypocenter linked to it in public mode behind Caddy (HTTPS), then the first live incident.
#   cd ~/hypocenter && bash deploy/flagsmith-server.sh
# Needs Docker, python3-venv and ports 80/443 open. No Flagsmith account or key: Flagsmith's own login is generated
# here (flagsmith/local-credentials.env), and Flagsmith's ports stay closed to the internet (only 80/443 are open).
set -e
cd "$(dirname "$0")/.."
DOMAIN=$(curl -s https://checkip.amazonaws.com | tr . -).sslip.io
test -f .env || printf 'DOMAIN=%s\nFAULTLINE_INGEST_TOKEN=%s\n' "$DOMAIN" "$(openssl rand -hex 16)" > .env

docker compose -f flagsmith/docker-compose.flagsmith.yml -p hypo-flagsmith up -d
test -x flagsmith/.venv/bin/python || (python3 -m venv flagsmith/.venv && flagsmith/.venv/bin/pip -q install "flagsmith>=6.3.0")
for i in $(seq 1 90); do curl -sf http://localhost:8000/health/liveness/ >/dev/null && break; sleep 5; done
(cd flagsmith && .venv/bin/python bootstrap.py)

docker compose -f docker-compose.yml -f flagsmith/docker-compose.link.yml -f docker-compose.public.yml \
  -f deploy/docker-compose.server.yml up -d --build
bash scripts/wait-for.sh http://localhost:8090/api/health

# a fresh incident now and every 3 hours; the fix waits for a visitor's approval
(crontab -l 2>/dev/null | grep -v live-incident; echo "0 */3 * * * $PWD/deploy/live-incident.sh > $HOME/live.log 2>&1") | crontab -
setsid nohup deploy/live-incident.sh > "$HOME/live.log" 2>&1 < /dev/null &
echo "https://$DOMAIN/app?incident=INC-501"
