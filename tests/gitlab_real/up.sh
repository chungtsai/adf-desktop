#!/usr/bin/env bash
# 產生測試用 CA 與伺服器憑證、隨機 root 密碼，並啟動容器。可重複執行。
set -euo pipefail
cd "$(dirname "$0")"
umask 077
mkdir -p .local/ssl
if [ ! -f .local/env ]; then
  echo "GITLAB_ROOT_PASSWORD=$(openssl rand -hex 16)" > .local/env
fi
if [ ! -f .local/ca.pem ]; then
  openssl req -x509 -newkey rsa:2048 -nodes -days 365 -subj "/CN=ADF Desktop Test CA" \
    -keyout .local/ca.key -out .local/ca.pem 2>/dev/null
  openssl req -newkey rsa:2048 -nodes -subj "/CN=localhost" \
    -keyout .local/ssl/server.key -out .local/server.csr 2>/dev/null
  printf 'subjectAltName=DNS:localhost,IP:127.0.0.1\nbasicConstraints=CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n' > .local/ext
  openssl x509 -req -in .local/server.csr -CA .local/ca.pem -CAkey .local/ca.key -CAcreateserial \
    -days 365 -extfile .local/ext -out .local/ssl/server.crt 2>/dev/null
fi
docker compose --env-file .local/env up -d
