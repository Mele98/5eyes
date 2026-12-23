#!/usr/bin/env bash
# H-226 B1c: Ende-zu-Ende-Probe des Server-Images (CI, Workflow container_build.yml).
#
# Voraussetzung: Image $IMAGE gebaut, PostgreSQL unter 127.0.0.1:5432 mit
# Superuser postgres/postgres (nur Wegwerf-CI-Dienst). Ablauf wie beim Institut:
#   Laufzeiteigenschaften -> Sperre ohne Betriebswerte -> Rollenmatrix (roles)
#   -> Migrator als <p>_migrator mit -c role=<p>_owner -> Rollenmatrix (grants)
#   -> zwei Web-Replikate (read-only, App-Rolle) bereit -> ein Worker aktiv,
#   ein zweiter mit WORKER_LEASE_HELD abgewiesen.
set -euo pipefail

IMAGE="${IMAGE:?IMAGE fehlt}"
DB_HOST=127.0.0.1
PW="ci-$(python3 -c 'import secrets; print(secrets.token_hex(12))')"
KEK="$(python3 -c 'import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())')"
SECRET="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
DBA_URL="postgresql+psycopg://postgres:postgres@${DB_HOST}:5432/postgres"
# H-226 B2: Software-Schluesselbund nur fuer diese Wegwerf-Probe (app_env development).
JOURNAL_KEY="$(python3 -c 'import base64, os; print(base64.b64encode(os.urandom(32)).decode())')"
KEYRING="{\"ci1\": \"$(python3 -c 'import base64, os; print(base64.b64encode(os.urandom(32)).decode())')\"}"

role_url() {  # $1 Benutzer, $2 optionale Rolle
  local opts="-csearch_path%3Dares"
  if [ -n "${2:-}" ]; then opts="${opts}%20-crole%3D$2"; fi
  echo "postgresql+psycopg://$1:${PW}@${DB_HOST}:5432/postgres?options=${opts}"
}

COMMON=(--network host --read-only --tmpfs /tmp:rw,size=64m
  -e DEPLOYMENT_MODE=single_company -e DB_POOL_SIZE=2 -e DB_MAX_OVERFLOW=0
  -e DB_CONNECT_TIMEOUT_SECONDS=5 -e DB_STATEMENT_TIMEOUT_MS=60000 -e DB_LOCK_TIMEOUT_MS=10000
  -e DB_IDLE_IN_TRANSACTION_TIMEOUT_MS=120000 -e TENANT_MASTER_KEK="${KEK}" -e SECRET_KEY="${SECRET}"
  -e PRICE_SCHEDULER_ENABLED=false -e KEK_PROVIDER=local -e KEK_CURRENT_VERSION=ci1
  -e KEK_LOCAL_KEYRING="${KEYRING}" -e DB_RLS_TRUST_ROLE=ares_runtime
  -e WORKER_LEASE_SECONDS=60 -e WORKER_HEARTBEAT_SECONDS=15 -e ERASURE_JOURNAL_DIR=/tmp/erasure-journal
  -e ERASURE_JOURNAL_KEY="${JOURNAL_KEY}" -e ERASURE_JOURNAL_HEAD_DIR=/tmp/erasure-head)

echo "::group::Laufzeiteigenschaften"
docker run --rm --read-only --tmpfs /tmp "${IMAGE}" -c "
import os, shutil
assert os.getuid() == 10001 and os.getgid() == 10001, (os.getuid(), os.getgid())
for shell in ('sh', 'bash', 'dash'):
    assert shutil.which(shell) is None, shell
assert not os.path.exists('/app/ares-backend/tests')
assert os.path.isfile('/app/ares-desktop/frontend/reporting/dist/index.html')
assert os.environ['SERVER_PROFILE'] == 'true'
print('runtime ok')"
echo "::endgroup::"

echo "::group::Ohne Betriebswerte startet nichts"
set +e
out="$(docker run --rm --read-only --tmpfs /tmp "${IMAGE}" -c 'import config' 2>&1)"
rc=$?
set -e
test "$rc" -ne 0
grep -q "SERVER_DATABASE_NOT_POSTGRES" <<<"$out"
echo "refused ok"
echo "::endgroup::"

echo "::group::Rollenmatrix (roles), Passwoerter"
docker run --rm --network host -e ARES_DBA_URL="${DBA_URL}" "${IMAGE}" \
  scripts/provision_postgres_roles.py --schema ares --prefix ares --phase roles --apply --admin-env ARES_DBA_URL
SET_PW=$(cat <<'PY'
import os
from sqlalchemy import create_engine, text
pw = os.environ["ROLE_PW"]
assert pw.replace("-", "").isalnum()
with create_engine(os.environ["ARES_DBA_URL"]).begin() as conn:
    for role in ("ares_migrator", "ares_app", "ares_worker"):
        conn.execute(text(f"ALTER ROLE \"{role}\" PASSWORD '{pw}'"))
print("passwords ok")
PY
)
docker run --rm --network host -e ARES_DBA_URL="${DBA_URL}" -e ROLE_PW="${PW}" "${IMAGE}" -c "${SET_PW}"
echo "::endgroup::"

echo "::group::Migrator"
docker run --rm "${COMMON[@]}" -e PROCESS_ROLE=migrator -e DATABASE_URL="$(role_url ares_migrator ares_owner)" \
  "${IMAGE}" scripts/server_migrate.py | tee /tmp/migrate.json
grep -q '"status": "migrated"' /tmp/migrate.json
grep -q '"client_pii_keys"' /tmp/migrate.json
grep -q '"tenant_deks"' /tmp/migrate.json
grep -q '"erasure_journal": "initialized"' /tmp/migrate.json
docker run --rm --network host -e ARES_DBA_URL="${DBA_URL}" "${IMAGE}" \
  scripts/provision_postgres_roles.py --schema ares --prefix ares --phase grants --apply --admin-env ARES_DBA_URL
echo "::endgroup::"

echo "::group::Zwei Web-Replikate"
for port in 8001 8002; do
  docker run -d --name "ares-web-${port}" "${COMMON[@]}" -e PROCESS_ROLE=web \
    -e DATABASE_URL="$(role_url ares_app)" "${IMAGE}" -m uvicorn main:app --host 127.0.0.1 --port "${port}" --no-proxy-headers
done
for port in 8001 8002; do
  ok=0
  for _ in $(seq 1 60); do
    if curl -fsS "http://127.0.0.1:${port}/health/ready" >/dev/null 2>&1; then ok=1; break; fi
    sleep 2
  done
  if [ "$ok" -ne 1 ]; then docker logs "ares-web-${port}" | tail -50; exit 1; fi
  echo "web ${port} ready"
done
echo "::endgroup::"

echo "::group::Worker-Sperre"
docker run -d --name ares-worker-1 "${COMMON[@]}" -e PROCESS_ROLE=worker \
  -e DATABASE_URL="$(role_url ares_worker)" "${IMAGE}" scripts/server_worker.py
for _ in $(seq 1 30); do
  if docker logs ares-worker-1 2>/dev/null | grep -q '"status": "running"'; then break; fi
  sleep 2
done
docker logs ares-worker-1 | grep -q '"status": "running"'
set +e
second="$(docker run --rm "${COMMON[@]}" -e PROCESS_ROLE=worker -e DATABASE_URL="$(role_url ares_worker)" \
  "${IMAGE}" scripts/server_worker.py 2>&1)"
rc=$?
set -e
test "$rc" -eq 2
grep -q "WORKER_LEASE_HELD" <<<"$second"
echo "worker lease ok"
echo "::endgroup::"

docker rm -f ares-web-8001 ares-web-8002 ares-worker-1 >/dev/null
echo "container smoke ok"
