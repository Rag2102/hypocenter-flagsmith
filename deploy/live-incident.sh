#!/bin/bash
# A fresh live incident on the demo server: Kestrel's graph rebuilt, the shop and fresh monitoring, then the bad
# flag's experiment started (demo_incident.py manual). The fix waits for a visitor to approve it in the app.
# deploy/flagsmith-server.sh runs it once and then every 3 hours from cron.
cd "$(dirname "$0")/.." || exit 1
C="docker compose -f docker-compose.yml -f flagsmith/docker-compose.link.yml -f docker-compose.public.yml -f deploy/docker-compose.server.yml"
SHOP="docker compose -f flagsmith/docker-compose.shop.yml -p hypo-shop"
pkill -f demo_incident.py 2>/dev/null
$C exec -T app python -c "from faultline import seed; seed.build('kestrel', force=True)"
$SHOP up -d --build
$SHOP up -d --force-recreate prometheus alertmanager
cd flagsmith && timeout 1800 .venv/bin/python demo_incident.py manual
