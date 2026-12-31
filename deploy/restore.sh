#!/usr/bin/env bash
# Restaura um backup POR CIMA do banco atual. Uso: bash deploy/restore.sh backups/arquivo.dump.enc
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f "${1:-}" ] || { echo "Uso: bash deploy/restore.sh backups/arquivo.dump.enc"; exit 1; }
read -rp "Isto substitui todos os dados atuais. Digite RESTAURAR: " ok
[ "$ok" = RESTAURAR ] || exit 1
BACKUP_PASSPHRASE=$(grep '^BACKUP_PASSPHRASE=' .env | cut -d= -f2-); export BACKUP_PASSPHRASE
plain=$(mktemp); trap 'rm -f "$plain"' EXIT
openssl enc -d -aes-256-cbc -pbkdf2 -pass env:BACKUP_PASSPHRASE -in "$1" -out "$plain"  # falha aqui não toca no banco
docker compose stop app worker
docker compose exec -T db pg_restore -U pixbot -d pixbot --clean --if-exists --single-transaction < "$plain"
docker compose up -d
echo "Restaurado."
