#!/usr/bin/env bash
# Backup diário criptografado do banco. Mantém 14 dias no servidor e envia para fora se RCLONE_REMOTE existir.
set -euo pipefail
cd "$(dirname "$0")/.."
value() { grep "^$1=" .env | head -1 | cut -d= -f2-; }
BACKUP_PASSPHRASE=$(value BACKUP_PASSPHRASE); export BACKUP_PASSPHRASE
[ -n "$BACKUP_PASSPHRASE" ] || { echo "BACKUP_PASSPHRASE vazia no .env"; exit 1; }
umask 077
mkdir -p backups
file="backups/pixbot-$(date +%Y%m%d-%H%M%S).dump.enc"
docker compose exec -T db pg_dump -U pixbot -Fc pixbot | openssl enc -aes-256-cbc -pbkdf2 -salt -pass env:BACKUP_PASSPHRASE -out "$file.tmp"
mv "$file.tmp" "$file"
find backups -name 'pixbot-*.dump.enc' -mtime +14 -delete
remote=$(value RCLONE_REMOTE)
if [ -n "$remote" ]; then rclone copy "$file" "$remote"; echo "$(date -Is) $file enviado para $remote"
else echo "$(date -Is) $file salvo SÓ neste servidor: configure RCLONE_REMOTE"; fi
