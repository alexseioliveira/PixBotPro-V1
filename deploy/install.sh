#!/usr/bin/env bash
# Primeira instalação em Ubuntu 24.04. Pode ser executado de novo sem perder dados.
set -euo pipefail
cd "$(dirname "$0")/.."
[ "$(id -u)" = 0 ] || { echo "Execute com: sudo bash deploy/install.sh"; exit 1; }

if ! docker compose version >/dev/null 2>&1; then
  echo "==> Instalando o Docker"
  apt-get update -qq
  apt-get install -y -qq docker.io docker-buildx docker-compose-v2
fi

if [ ! -f .env ]; then
  read -rp "Domínio do painel (ex.: app.seudominio.com.br): " domain
  [[ "$domain" =~ ^[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$ ]] || { echo "Domínio inválido."; exit 1; }
  read -rp "E-mail de contato para privacidade (LGPD): " contact
  umask 077
  # Fernet exige 32 bytes em base64 no formato URL.
  key=$(openssl rand -base64 32 | tr '+/' '-_')
  cat > .env <<EOF
DOMAIN=$domain
POSTGRES_PASSWORD=$(openssl rand -hex 24)
ENCRYPTION_KEYS=$key
SIGNUP_ENABLED=false
PRIVACY_CONTACT=$contact
PLATFORM_PUSHINPAY_ACCOUNT_ID=
BACKUP_PASSPHRASE=$(openssl rand -hex 24)
RCLONE_REMOTE=
EOF
  echo "==> Arquivo .env criado com senhas aleatórias."
fi

if command -v ufw >/dev/null; then
  ufw allow OpenSSH >/dev/null; ufw allow 80/tcp >/dev/null; ufw allow 443/tcp >/dev/null
  ufw --force enable >/dev/null
fi

docker compose up -d --build
echo "17 3 * * * root $(pwd)/deploy/backup.sh >> /var/log/pixbot-backup.log 2>&1" > /etc/cron.d/pixbot-backup

cat <<EOF

Instalado. Próximos passos:
 1. GUARDE uma cópia do arquivo .env fora do servidor. Sem ENCRYPTION_KEYS e BACKUP_PASSPHRASE
    não é possível recuperar os tokens nem abrir os backups.
 2. Crie seu acesso de dono:
    docker compose exec app python -m app.cli criar-superadmin seu@email.com
 3. Abra https://$(grep ^DOMAIN= .env | cut -d= -f2)
EOF
