#!/usr/bin/env bash
# Atualiza para a versão mais nova do GitHub, com backup antes.
set -euo pipefail
cd "$(dirname "$0")/.."
bash deploy/backup.sh
git pull --ff-only
docker compose up -d --build --remove-orphans
for _ in $(seq 30); do
  if docker compose exec -T app python -c "import urllib.request as u; u.urlopen('http://localhost:8000/saude', timeout=3)" 2>/dev/null; then
    echo "Atualizado e funcionando."; exit 0
  fi
  sleep 3
done
echo "O sistema não respondeu. Veja: docker compose logs --tail 80 app worker migrate"; exit 1
