# syntax=docker/dockerfile:1
#
# H-226 B1c: Server-Image fuer den Selbstbetrieb durch ein Institut.
# Ein Image fuer alle drei Prozessarten (ADR-016 E2); die Rolle waehlt die
# Umgebung (PROCESS_ROLE) bzw. das Kommando:
#   Web       python -m uvicorn main:app --host 0.0.0.0 --port 8000 --no-proxy-headers   (Standard)
#   Worker    python scripts/server_worker.py
#   Migrator  python scripts/server_migrate.py                         (Deployment-Job)
#
# Eigenschaften (geprueft in tests/test_h226_b1c_container.py, gebaut in CI):
# - Basis-Images per Digest gepinnt; Python-Abhaengigkeiten hashgebunden
#   (requirements-server.lock, Teilmenge der auditierten Release-Lock-Datei);
# - Laufzeit-Image ohne Build-Werkzeuge, ohne Shell, ohne Tests, ohne .env;
# - laeuft als unprivilegierter Benutzer 10001; Root-Dateisystem kann
#   read-only gemountet werden (beschreibbar nur /tmp);
# - SERVER_PROFILE=true: ohne Betriebswerte startet kein Prozess. DB_PATH zeigt
#   bewusst auf einen nie benutzten Pfad: im Serverprofil gilt nur PostgreSQL
#   (DATABASE_URL); der Owner-DB-Schutz bleibt unveraendert aktiv.
#
# Build (Kontext = Repository-Wurzel):
#   docker build -f ares-backend/container/Dockerfile -t ares-server:<version> .

ARG PYTHON_IMAGE=python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
ARG NODE_IMAGE=node:24-bookworm-slim@sha256:f3690d9da7fcdea20facb2f14f08cbd0f6e442164d8b4bae44f11e850597b48f

# --- Reporting-Oberflaeche (statische Dateien) --------------------------------
FROM ${NODE_IMAGE} AS reporting
WORKDIR /src/reporting
COPY ares-desktop/frontend/reporting/package.json ares-desktop/frontend/reporting/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY ares-desktop/frontend/reporting/ ./
RUN npm run build

# --- Python-Abhaengigkeiten (hashgebunden) ------------------------------------
FROM ${PYTHON_IMAGE} AS python-deps
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
COPY ares-backend/requirements-server.lock /tmp/requirements-server.lock
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --require-hashes --no-deps -r /tmp/requirements-server.lock

# --- Laufzeit ------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS runtime
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    LOG_DIR=/tmp/ares-logs \
    DB_PATH=/tmp/ares-server/kein-sqlite-im-serverprofil.db \
    SERVER_PROFILE=true \
    PROCESS_ROLE=web
RUN groupadd --system --gid 10001 ares \
    && useradd --system --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin ares
COPY --from=python-deps /opt/venv /opt/venv
# K-16: ares-backend/ enthaelt THIRD_PARTY_NOTICES.md (Hinweise und Lizenztexte der
# Drittkomponenten) -> /app/ares-backend/THIRD_PARTY_NOTICES.md. Die Python-Pakete
# (auch die unter LGPL) liegen als einzelne Dateien in /opt/venv und bleiben ersetzbar.
COPY ares-backend/ /app/ares-backend/
COPY ares-desktop/frontend/ /app/ares-desktop/frontend/
COPY --from=reporting /src/reporting/dist /app/ares-desktop/frontend/reporting/dist
# Bytecode vorab (read-only Root-Dateisystem), danach die Shells entfernen:
# keine interaktive Shell im Laufzeit-Image (H-226 §7.1; ohne Shell sind auch
# apt/dpkg-Wartungsskripte nicht mehr ausfuehrbar).
RUN python -m compileall -q /app/ares-backend /opt/venv \
    && rm -rf /app/ares-desktop/frontend/reporting/node_modules /app/ares-desktop/frontend/reporting/src
RUN ["/usr/bin/rm", "-f", "/usr/bin/sh", "/usr/bin/dash", "/usr/bin/bash", "/usr/bin/rbash", "/bin/sh", "/bin/dash", "/bin/bash", "/bin/rbash"]
USER 10001:10001
WORKDIR /app/ares-backend
EXPOSE 8000
ENTRYPOINT ["python"]
CMD ["-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers"]
