#!/usr/bin/env bash
# Write or refresh the root-only .env for deploy/docker-compose.selfhost.yml.
# Fork-only (see FORK.md). Run from the checkout on the server, as root:
#
#   deploy/init-env.sh            # then: docker compose up -d --build
#
# - Creates .env (mode 0600) on the first run, with fresh random secrets
#   generated here, on the server. Secrets are never printed.
# - On later runs keeps every existing value and only adds missing keys,
#   then sets SECURO_COMMIT to the checked-out commit, so the images built by
#   the next `up --build` are tagged with what is actually deployed.
# - SECURO_BIND_IP: from the environment, else the value already in .env,
#   else this machine's Tailscale IPv4.
set -euo pipefail

cd "$(dirname "$0")/.."
ENV_FILE=.env
umask 077

rand() { openssl rand -hex "$1"; }

if [ -e "$ENV_FILE" ] && [ ! -O "$ENV_FILE" ]; then
  echo "refusing: $ENV_FILE is not owned by $(id -un)" >&2
  exit 1
fi
touch "$ENV_FILE"
chmod 600 "$ENV_FILE"

has_key() { grep -qE "^$1=" "$ENV_FILE"; }
add_key() { has_key "$1" || printf '%s=%s\n' "$1" "$2" >>"$ENV_FILE"; }
set_key() {
  if has_key "$1"; then
    local tmp
    tmp=$(mktemp "$ENV_FILE.XXXXXX")
    awk -v k="$1" -v v="$2" 'BEGIN{FS=OFS="="} $1==k {print k "=" v; next} {print}' "$ENV_FILE" >"$tmp"
    chmod 600 "$tmp"
    mv "$tmp" "$ENV_FILE"
  else
    printf '%s=%s\n' "$1" "$2" >>"$ENV_FILE"
  fi
}

commit=$(git rev-parse HEAD)
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "refusing: the checkout has local changes; deploy a clean commit" >&2
  exit 1
fi

current_bind_ip=$(sed -n 's/^SECURO_BIND_IP=//p' "$ENV_FILE" | head -n1)
bind_ip=${SECURO_BIND_IP:-${current_bind_ip:-$(tailscale ip -4 2>/dev/null | head -n1 || true)}}
if [ -z "$bind_ip" ]; then
  echo "no Tailscale IPv4 found; set SECURO_BIND_IP (or join the tailnet first)" >&2
  exit 1
fi

add_key COMPOSE_FILE docker-compose.prod.yml:deploy/docker-compose.selfhost.yml
set_key SECURO_COMMIT "$commit"
set_key SECURO_BIND_IP "$bind_ip"
add_key FRONTEND_URL "http://$bind_ip:3000"
add_key REGISTRATION_ENABLED false

# Generated once; changing SECRET_KEY later makes saved credentials unreadable.
add_key POSTGRES_PASSWORD "$(rand 24)"
add_key SECRET_KEY "$(rand 32)"
add_key AGENTS_MCP_JWT_SECRET "$(rand 32)"
add_key MCP_DB_USER securo_mcp_ro
add_key MCP_DB_PASSWORD "$(rand 24)"
# The mcp-server's own throwaway key: deliberately not SECRET_KEY.
add_key MCP_SERVER_SECRET_KEY "$(rand 32)"

# Filled in by the owner (Pluggy dashboard > Applications). Left empty here.
add_key PLUGGY_CLIENT_ID ""
add_key PLUGGY_CLIENT_SECRET ""

echo "$ENV_FILE ready (mode $(stat -c %a "$ENV_FILE")), SECURO_COMMIT=$commit, SECURO_BIND_IP=$bind_ip"
