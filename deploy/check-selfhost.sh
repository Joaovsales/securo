#!/usr/bin/env bash
# Checks for deploy/docker-compose.selfhost.yml. Fork-only (see FORK.md).
#
#   deploy/check-selfhost.sh          # static: render the Compose config with
#                                     # dummy values and check the audit
#                                     # conditions. Runs anywhere with Docker
#                                     # Compose; touches no container.
#   deploy/check-selfhost.sh --live   # on the server, against the running
#                                     # stack: listeners, the mcp-server's
#                                     # environment and its database role.
#
# Prints no secret: values are compared, never shown.
set -euo pipefail
cd "$(dirname "$0")/.."

static_check() {
  local tmp
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' RETURN
  cat >"$tmp/env" <<'EOF'
SECURO_COMMIT=0123456789abcdef0123456789abcdef01234567
SECURO_BIND_IP=100.64.0.1
FRONTEND_URL=http://100.64.0.1:3000
POSTGRES_PASSWORD=dummy-postgres-password
SECRET_KEY=dummy-app-secret-key-0123456789abcdef0123456789
AGENTS_MCP_JWT_SECRET=dummy-mcp-jwt-secret
MCP_DB_PASSWORD=dummy-mcp-db-password
MCP_SERVER_SECRET_KEY=dummy-mcp-server-own-key-0123456789abcdef0123
PLUGGY_CLIENT_ID=dummy-pluggy-id
PLUGGY_CLIENT_SECRET=dummy-pluggy-secret
EOF
  # The shell's environment wins over --env-file in Compose: clear every key
  # the dummy file sets, so a caller's real values (or a test runner's) can't
  # leak into, or skew, the rendered config.
  (
    while IFS='=' read -r key _; do unset "$key"; done <"$tmp/env"
    unset COMPOSE_FILE COMPOSE_PROJECT_NAME COMPOSE_PROFILES
    docker compose --env-file "$tmp/env" \
      -f docker-compose.prod.yml -f deploy/docker-compose.selfhost.yml \
      config --format json >"$tmp/config.json"
  )
  python3 - "$tmp/config.json" "$tmp/env" <<'PY'
import json, sys

cfg = json.load(open(sys.argv[1]))
env = dict(l.strip().split("=", 1) for l in open(sys.argv[2]) if "=" in l)
services = cfg["services"]
errors = []

def check(cond, msg):
    if not cond:
        errors.append(msg)

commit = env["SECURO_COMMIT"]
allowed_hosts = {env["SECURO_BIND_IP"], "127.0.0.1"}

# 1. Images: built from this checkout, tagged with the commit; nothing upstream.
for name, svc in services.items():
    image = svc.get("image", "")
    check("securo-finance" not in image, f"{name}: still uses upstream image {image}")
    if name in ("migrate", "backend", "celery-worker", "celery-beat", "mcp-server", "frontend"):
        check("build" in svc, f"{name}: has no build section")
        check(image.endswith(":" + commit), f"{name}: image {image} not tagged with SECURO_COMMIT")

# 2. Published ports: never every interface.
for name, svc in services.items():
    for port in svc.get("ports", []):
        host_ip = port.get("host_ip", "")
        check(host_ip in allowed_hosts, f"{name}: port {port.get('published')} binds {host_ip or '0.0.0.0'}")

# 3. Outbound switches off on every app service.
must_be_false = [
    "PERFORMANCE_BENCHMARKS_ENABLED", "TESOURO_DIRETO_ENABLED", "PLUGINS_ENABLED",
    "EMAIL_ENABLED", "SIMPLEFIN_ENABLED", "OIDC_ENABLED", "BRASILAPI_INSTITUTION_LOOKUP_ENABLED",
]
for name in ("migrate", "backend", "celery-worker", "celery-beat"):
    e = services[name]["environment"]
    for key in must_be_false:
        check(str(e.get(key, "")).lower() == "false", f"{name}: {key} is {e.get(key)!r}")
    check(not e.get("AGENTS_EXTRA_MCP_SERVERS"), f"{name}: AGENTS_EXTRA_MCP_SERVERS set")
    check(e.get("REQUIRE_SECRET_KEY") == "true", f"{name}: REQUIRE_SECRET_KEY not true")
    check(e.get("REGISTRATION_ENABLED") == "false", f"{name}: REGISTRATION_ENABLED not false")

# 4. mcp-server (audit F-11): own environment, read-only role, no app secrets.
mcp = services.get("mcp-server")
check(mcp is not None and not mcp.get("profiles"), "mcp-server: not started by default")
if mcp:
    e = mcp["environment"]
    forbidden_prefixes = (
        "PLUGGY_", "ENABLE_BANKING_", "SIMPLEFIN_", "OIDC_", "STORAGE_S3_", "SMTP_",
        "RESEND_", "PLUGINS_RUNNER_TOKEN", "PLUGINS_EGRESS_SECRET", "OPENEXCHANGERATES_",
        "AGENTS_OPENAI_API_KEY", "AGENTS_ANTHROPIC_API_KEY", "AGENTS_OPENAI_COMPAT_API_KEY",
        "REDIS_URL", "POSTGRES_PASSWORD",
    )
    leaked = sorted(k for k in e if k.startswith(forbidden_prefixes))
    check(not leaked, f"mcp-server: carries {leaked}")
    check(e.get("SECRET_KEY") != env["SECRET_KEY"], "mcp-server: has the app SECRET_KEY")
    check(e.get("SECRET_KEY") == env["MCP_SERVER_SECRET_KEY"], "mcp-server: SECRET_KEY is not its own")
    url = e.get("DATABASE_URL", "")
    check("://securo_mcp_ro:" in url, "mcp-server: DATABASE_URL is not the read-only role")
    check(env["POSTGRES_PASSWORD"] not in url, "mcp-server: DATABASE_URL carries the owner password")
    check(list(mcp.get("networks", {})) == ["mcp"], f"mcp-server: networks {list(mcp.get('networks', {}))}")
    check(e.get("AGENTS_MCP_JWT_SECRET") == env["AGENTS_MCP_JWT_SECRET"], "mcp-server: JWT secret differs from the app's")
    check(not any(v.get("source") == "attachments" for v in mcp.get("volumes", [])), "mcp-server: mounts attachments")
# Only the database and the API (for the in-app assistant) share mcp-server's
# network; above all not Redis, the Celery broker.
on_mcp = sorted(n for n, svc in services.items() if "mcp" in svc.get("networks", {}))
check(on_mcp == ["backend", "db", "mcp-server"], f"mcp network members: {on_mcp}")
check("mcp" in services["db"].get("networks", {}), "db is not on the mcp network")
check("db-roles" in services, "db-roles service missing")

if errors:
    print("selfhost static check FAILED:")
    for e in errors:
        print("  -", e)
    sys.exit(1)
print(f"selfhost static check OK ({len(services)} services)")
PY
}

live_check() {
  local fail=0
  echo "== listeners for 3000/8000/8765 =="
  local wide
  wide=$(ss -Htln | awk '{print $4}' | grep -E ':(3000|8000|8765)$' || true)
  echo "$wide"
  if echo "$wide" | grep -qE '^(0\.0\.0\.0|\*|\[::\]):'; then
    echo "FAIL: a published port listens on every interface"; fail=1
  fi

  echo "== mcp-server environment =="
  local app_key mcp_env
  app_key=$(grep -E '^SECRET_KEY=' .env | cut -d= -f2-)
  mcp_env=$(docker compose exec -T mcp-server env)
  if [ -n "$app_key" ] && grep -qF -- "$app_key" <<<"$mcp_env"; then
    echo "FAIL: the app SECRET_KEY is in the mcp-server environment"; fail=1
  else
    echo "ok: app SECRET_KEY absent"
  fi
  if grep -qE '^(PLUGGY_|ENABLE_BANKING_|REDIS_URL|POSTGRES_PASSWORD|STORAGE_S3_|SMTP_|RESEND_)' <<<"$mcp_env"; then
    echo "FAIL: provider/infra secrets present"; fail=1
  else
    echo "ok: no provider secrets, no REDIS_URL"
  fi

  echo "== mcp-server network =="
  if docker compose exec -T mcp-server python -c \
      "import socket; socket.create_connection(('redis', 6379), 3)" >/dev/null 2>&1; then
    echo "FAIL: mcp-server can reach Redis"; fail=1
  else
    echo "ok: mcp-server cannot reach Redis"
  fi

  echo "== mcp-server database role =="
  docker compose exec -T mcp-server python - <<'PY' || fail=1
import asyncio, os
import asyncpg

ATTEMPTS = [
    ("INSERT (default tx)", "INSERT INTO payees SELECT * FROM payees WHERE false"),
    ("INSERT (READ WRITE tx)", "BEGIN READ WRITE; INSERT INTO payees SELECT * FROM payees WHERE false"),
    ("UPDATE (READ WRITE tx)", "BEGIN READ WRITE; UPDATE users SET is_active = is_active WHERE false"),
    ("DELETE (READ WRITE tx)", "BEGIN READ WRITE; DELETE FROM transactions WHERE false"),
    ("CREATE (READ WRITE tx)", "BEGIN READ WRITE; CREATE TABLE mcp_probe (id int)"),
]

async def main():
    url = os.environ["DATABASE_URL"].replace("postgresql+asyncpg://", "postgresql://")
    conn = await asyncpg.connect(url)
    who = await conn.fetchval("select current_user")
    n = await conn.fetchval("select count(*) from information_schema.tables where table_schema='public'")
    print(f"connected as {who}; SELECT works ({n} tables visible)")
    ok = True
    for label, sql in ATTEMPTS:
        try:
            await conn.execute(sql)
            print(f"FAIL {label}: succeeded")
            ok = False
        except asyncpg.PostgresError as exc:
            print(f"ok   {label}: {type(exc).__name__}: {exc}")
        finally:
            if conn.is_in_transaction():
                await conn.execute("ROLLBACK")
    await conn.close()
    raise SystemExit(0 if ok else 1)

asyncio.run(main())
PY

  echo "== mcp-server /health =="
  docker compose exec -T mcp-server python -c \
    "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8765/health').read().decode())" || fail=1

  if [ "$fail" -ne 0 ]; then echo "selfhost live check FAILED"; exit 1; fi
  echo "selfhost live check OK"
}

case "${1:-}" in
  --live) live_check ;;
  "") static_check ;;
  *) echo "usage: $0 [--live]" >&2; exit 2 ;;
esac
