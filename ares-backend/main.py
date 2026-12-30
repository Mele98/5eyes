from contextlib import asynccontextmanager
import logging
import sys
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from config import KekStoreError, PackagedDatabaseError, PackagedSecretKeyError, build_sha, effective_version, ensure_tenant_master_kek, refuse_owner_db_settings, require_packaged_database, require_packaged_secret_key, require_tenant_master_kek, settings, write_startup_failure_status
from core.logging_setup import configure_logging
from core.middleware import (
    DesktopLaunchGuardMiddleware,
    MaxBodySizeMiddleware,
    RequestContextMiddleware,
    StagedRestoreWriteGate,
    install_exception_handlers,
)
from database import TenantDeploymentError, init_db, warn_if_idle_in_transaction_timeout_too_low
from services.server_profile import (
    backup_before_schema_migration, http_startup_plan, mark_schema_migrated, start_background_jobs,
    stop_background_jobs, verify_server_schema,
)

# Import all models so SQLAlchemy registers them
import models.allocation  # noqa
import models.clients  # noqa
import models.client_login  # noqa  Sprint U-36 (2026-06-06)
import models.jurisdiction  # noqa  WP1 (2026-07-30) — Home-Bias/CMA pro Jurisdiktion
import models.mandates  # noqa
import models.profiling  # noqa
import models.review  # noqa
import models.users  # noqa
import models.snapshots  # noqa
import models.tenant  # noqa  Sprint T1 (2026-06-08) — 3-Tier-Foundation
import models.tax  # noqa
from routers.api_v1 import admin_router as dual_control_router, nav_history_router, router as api_v1_router  # H-226 B4a/C-H260-01, D1-6
from routers.oidc import router as oidc_router  # H-226 B3a: Unternehmens-Login
from routers.scim import router as scim_router  # H-226 B3b: SCIM (Machine Principal)
from routers.allocation import router as allocation_router, seed_reference_data_at_bootstrap
from routers.auth import router as auth_router, run_startup_probe as run_login_guard_startup_probe, users_router
from routers.client_portal import router as client_portal_router
from routers.cost_disclosure import router as cost_disclosure_router  # FIDLEG Art. 8/9 (2026-06-08)
from routers.privacy import (  # PRIVACY-001 (2026-10-27); H10 C-DSG-03 Egress-Schutz
    install_egress_guard,
    router as privacy_router,
    uninstall_egress_guard,
)
from routers.eligibility_overrides import router as eligibility_overrides_router  # ELIG-OVERRIDE-CAPTURE-001
from routers.cma_policy import router as cma_policy_router  # CMA-001
from routers.clients import kyc_approvals_router, router as clients_router
from routers.health import router as health_router
from routers.jurisdiction import (  # WP3 (2026-07-31) — Jurisdiktions-Verwaltung + CMA-Freigabe
    cma_approval_router,
    router as jurisdiction_router,
)
from routers.mandates import router as mandates_router
from routers.market_data import router as market_data_router
from routers.portfolio_handoff import router as portfolio_handoff_router
from routers.prices import router as prices_router
from routers.profiling import router as profiling_router
from routers.protocol_bausteine import router as protocol_bausteine_router  # Bug-#13a (2026-06-07)
from routers.review import (
    dashboard_router,
    product_universe_router,
    products_router,
    recommendations_router,
    router as review_router,
)
from routers.fx_rates import router as fx_rates_router
from routers.pdf_reports import router as pdf_reports_router
from routers.snapshots import router as snapshots_router
# H-865-2/N-869-4: Startpruefung der Audit-Kette ueber routers.system (das
# services.audit bereits importiert; dort im Operator-Bypass fuer PG-RLS) --
# keine neue Modulkante fuer main.
from routers.system import backup_snapshot_anchor, installation_functions_scope, router as system_router, run_startup_audit_chain_check
from routers.tenants import (  # Sprint T4 (2026-06-08); Tier-1-Einzelfirmen-Gate (27.11.2026)
    enforce_deployment_mode_at_startup,
    router as tenants_router,
)
from routers.tax import router as tax_router
from routers.wealth import router as wealth_router
from routers.onsite_signature import router as onsite_signature_router  # SIGN-001 (2026-10-27)


logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize database and background services on startup."""
    # H11 N1: vor Logging/KEK/DB -- nie still auf die Owner-DB (Test/CI immer, sonst Opt-in).
    refuse_owner_db_settings(settings, context='Start')
    configure_logging()
    # H-226 B1: im Serverprofil bedient nur process_role=web HTTP; Web migriert
    # nicht, seedet nicht und startet keine Scheduler (ADR-016 E2).
    plan = http_startup_plan(settings)
    logger.info(
        'Starting application | app=%s version=%s env=%s host=%s port=%s scheduler_enabled=%s sqlcipher_enabled=%s',
        settings.app_name,
        settings.app_version,
        settings.app_env,
        settings.app_host,
        settings.app_port,
        settings.price_scheduler_enabled,
        settings.db_use_sqlcipher,
    )
    # EXE-P (H-187): die gepackte EXE startet nur mit SQLCipher und Schluessel
    # aus der DPAPI-Ablage (config.ensure_packaged_db_key, beim Import von
    # config angewendet) -- sonst klarer Startfehler, nie eine Klartext-DB.
    try:
        db_key_outcome = require_packaged_database(settings)
    except PackagedDatabaseError as exc:
        logger.critical('Start abgebrochen: %s', exc)
        raise
    logger.info('Datenbankschluessel (gepackte EXE): %s', db_key_outcome)
    # H-217 C-G1-02: die gepackte EXE signiert Anmeldungen nur mit ihrem eigenen,
    # DPAPI-geschuetzten Schluessel (config.ensure_packaged_secret_key) -- nie mit
    # dem Entwicklungs-Platzhalter oder einem Wert aus Umgebung/.env.
    try:
        secret_outcome = require_packaged_secret_key(settings)
    except PackagedSecretKeyError as exc:
        logger.critical('Start abgebrochen: %s', exc)
        raise
    logger.info('Anmeldeschluessel (gepackte EXE): %s', secret_outcome)
    # RB-1: Master-KEK vor init_db bereitstellen -- aus der DPAPI-Ablage laden
    # oder beim Erststart (noch keine Datenbank) erzeugen und ablegen. Aktiv
    # nur, wenn die Desktop-Shell TENANT_MASTER_KEK_FILE setzt. Geloggt wird
    # nur das Ergebnis, nie der Schluessel.
    try:
        kek_outcome = ensure_tenant_master_kek(settings)
    except KekStoreError as exc:
        logger.critical('Start abgebrochen: %s', exc)
        raise
    # Eine vorhandene Datenbank ohne KEK bricht schon in ensure_tenant_master_kek
    # ab (KEK_REQUIRED_FOR_EXISTING_DATA, A2b B-2) -- mit dem Hinweis auf
    # Migrator bzw. Ablage aus Sicherung/Treuhand, ohne eine KEK zu erzeugen.
    logger.info('Master-KEK: %s', kek_outcome)
    # W4-c / AF-4: ohne eigene Master-KEK startet Ares nicht (fail-closed;
    # kein Rueckfall auf SECRET_KEY oder einen Platzhalter). Pruefung aus config
    # (dieselbe, die services.tenant_crypto beim Entpacken anwendet).
    try:
        require_tenant_master_kek(settings)
    except KekStoreError as exc:
        logger.critical('Start abgebrochen: %s', exc)
        raise
    if plan.migrate_schema:
        # K-11: gepruefte Sicherung vor der Migration; ohne Sicherung keine
        # Migration (PRE_MIGRATION_BACKUP_FAILED, Statusdatei fuer die Shell).
        backup_before_schema_migration()
        init_db()
        mark_schema_migrated()
    else:
        verify_server_schema()
    # E4-7 (Audit H-284): Warnzeile, wenn PostgreSQL Verbindungen "idle in
    # transaction" frueher beendet, als ein Generate rechnet (kein Abbruch).
    warn_if_idle_in_transaction_timeout_too_low()
    # Tier-1-Einzelfirmen-Gate: nach Schema/Seed und vor jedem Dienst. Moduswechsel
    # nur bestaetigt und auditiert; im Modus single_company genau eine Firma
    # (count der Tenants) -- sonst bricht der Start hier ab (fail-closed).
    try:
        enforce_deployment_mode_at_startup()
    except TenantDeploymentError as exc:
        logger.critical('Start abgebrochen: %s', exc)
        raise
    # H-219 C-G1-17: Startprobe des Login-Schutzes (Schreiben/Lesen/Loeschen eines
    # neutralen Pruefschluessels, gleiche Engine und Rolle wie der Login). Im
    # Produktionsmodus (inkl. gepackter EXE) startet Ares ohne belastbaren Schutz
    # nicht (services/login_guard.py::run_startup_probe).
    run_login_guard_startup_probe()
    # H10 C-DSG-03 (DSG-Technikaudit 2026-11-11): ab hier laeuft jede
    # ausgehende Verbindung durch das Egress-Manifest (fail-closed); vor den
    # Schedulern, die Marktdaten holen.
    install_egress_guard()
    # U-32 / W2-804-01: Discover externe Tax-Regime-Plugins (Entry-Point
    # group 'ares.tax_regime', SDK 2.x). Ohne Erwartungs-Manifest bricht der
    # Boot NICHT ab wenn ein Plugin kaputt/inkompatibel ist (failed_plugins
    # werden geloggt). Mit gesetztem tax_plugin_expected_manifest ist jede
    # Bestandsabweichung ein harter Fehler und stoppt den Boot.
    try:
        from services.tax.plugin_inventory import TaxPluginInventoryError, load_external_tax_plugins
        load_external_tax_plugins(settings.tax_plugin_expected_manifest)
    except TaxPluginInventoryError:
        logger.critical('Tax-Plugin-Bestand verletzt das Erwartungs-Manifest - Boot abgebrochen')
        raise
    except Exception as exc:  # noqa: BLE001 — ohne Manifest darf Discovery Boot nicht stoppen
        logger.warning('Tax-Plugin-Discovery skipped due to error: %s', exc)
    try:
        from database import SessionLocal
        # d1chf2 (H-354 P2-C): Steuerparameter UND Jahresrenditen aus dem
        # Referenzpaket (Schweizer Anleihen) -- bestehende CHF-Mandate rechnen
        # nach dem Update ohne manuellen Backfill.
        from services.reference_data_seed import seed_reference_data

        if plan.seed_reference_data:  # Serverprofil: seedet nur der Migrator
            with SessionLocal() as db:
                seeded = seed_reference_data(db)
                db.commit()
            logger.info('Referenzdaten: %s', seeded.get('reference_annual_returns'))
    except Exception as exc:  # noqa: BLE001 - reference seed must not stop boot
        logger.warning('Referenzdaten-Seed skipped due to error: %s', exc)
    # H-865-2 (Pruefrunde #865): leichte Startpruefung der Audit-Kette.
    # Blockiert den Start bewusst NICHT (Verfuegbarkeit, Begruendung in
    # services/audit.py::run_startup_audit_chain_check); ein Bruch wird als
    # CRITICAL geloggt, Details ueber GET /admin/system/audit-log/verify.
    run_startup_audit_chain_check()
    # Serverprofil: Jobs laufen nur im Worker (scripts/server_worker.py).
    start_background_jobs(plan, snapshot_anchor=backup_snapshot_anchor)
    try:
        yield
    finally:
        stop_background_jobs()
        uninstall_egress_guard()
        logger.info('Application shutdown completed')



@asynccontextmanager
async def startup_status_lifespan(app: FastAPI):
    """S4b (H-208 / C-H207-06): bricht der Start vor der Betriebsbereitschaft
    ab, meldet das Backend der Desktop-Shell den typisierten Grund ueber die
    private Statusdatei (config.write_startup_failure_status) -- danach
    unveraendert derselbe Abbruch."""
    started = False
    try:
        async with lifespan(app):
            started = True
            yield
    except Exception as exc:
        if not started:
            write_startup_failure_status(settings, exc)
        raise

app = FastAPI(
    title="Ares API",
    version=settings.app_version,
    description="Ares — Lokale Beratungssoftware API",
    lifespan=startup_status_lifespan,
)
# K-2: fachliche Fehler (core.reason_codes.DomainError) zentral -> HTTP,
# byte-gleich zur bisherigen HTTPException-Antwort.
install_exception_handlers(app)
# H11: Referenzdaten-Seeding nach dem Bootstrap-Admin (statt in GET-Pfaden).
app.state.post_bootstrap_hooks = (seed_reference_data_at_bootstrap,)
app.add_middleware(RequestContextMiddleware)
# K-06: vorbereitete Wiederherstellung -> keine Aenderungen bis Neustart/Abbruch
# (innerhalb von CORS, damit die Ablehnung im Browser lesbar bleibt).
app.add_middleware(StagedRestoreWriteGate)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_origin_regex=settings.cors_allow_origin_regex,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# RESOURCE-001 (Codex-Audit 2026-08-27): zuletzt registriert, damit sie die
# aeusserste Middleware ist (Starlette baut den Stack so, dass die zuletzt
# per add_middleware() hinzugefuegte Schicht am weitesten aussen liegt,
# direkt nach dem eingebauten ServerErrorMiddleware) -- Body-Groesse wird so
# geprueft, bevor CORS/RequestContext/Routing ueberhaupt anfassen. Siehe
# core/middleware.py::MaxBodySizeMiddleware fuer Details.
app.add_middleware(MaxBodySizeMiddleware)
# H-224: Startgeheimnis + Host-Allowlist (wirkungslos ohne Konfiguration), ganz aussen.
app.add_middleware(DesktopLaunchGuardMiddleware)

app.include_router(health_router)
app.include_router(auth_router)
app.include_router(oidc_router)  # H-226 B3a
app.include_router(users_router)
app.include_router(clients_router)
app.include_router(kyc_approvals_router)
app.include_router(mandates_router)
app.include_router(profiling_router)
app.include_router(wealth_router)
app.include_router(allocation_router)
app.include_router(review_router)
app.include_router(products_router)
app.include_router(product_universe_router)
app.include_router(recommendations_router)
app.include_router(portfolio_handoff_router)
app.include_router(dashboard_router)
app.include_router(prices_router)
app.include_router(snapshots_router)
app.include_router(market_data_router)
app.include_router(fx_rates_router)
app.include_router(pdf_reports_router)
app.include_router(system_router)
app.include_router(tenants_router)  # Sprint T4 (2026-06-08)
app.include_router(tax_router)
app.include_router(client_portal_router)  # Sprint U-36 (2026-06-06)
app.include_router(protocol_bausteine_router)  # Bug-#13a (2026-06-07)
app.include_router(jurisdiction_router)  # WP3 (2026-07-31)
app.include_router(cma_approval_router)  # WP3 (2026-07-31)
app.include_router(cost_disclosure_router)  # FIDLEG Art. 8/9 Ex-ante (2026-06-08)
app.include_router(privacy_router)  # PRIVACY-001 (2026-10-27)
app.include_router(onsite_signature_router)  # SIGN-001 (2026-10-27)
app.include_router(eligibility_overrides_router)  # ELIG-OVERRIDE-CAPTURE-001
app.include_router(cma_policy_router)  # CMA-001 (2026-10-27)
app.include_router(api_v1_router)  # H-226 B4a: nur Machine Principals (DPoP)
app.include_router(dual_control_router)  # C-H260-01: Vier-Augen-Entscheide
app.include_router(nav_history_router)  # D1-6: NAV-Historie eigener Fonds
app.include_router(scim_router)  # H-226 B3b: nur Machine Principals (identities:provision)


# ---------------------------------------------------------------------------
# Bug-#6 (2026-06-07): Reporting-Sub-App vom Backend servieren
# ---------------------------------------------------------------------------
# Vorher: openReportingApp() oeffnete http://localhost:5173 — ein Vite-
# Dev-Server, der in der Demo/Produktion nicht laeuft. Resultat:
# ERR_CONNECTION_REFUSED. Fix: gebauter Reporting-Bundle wird unter
# /reporting/ als Static-Mount serviert, inkl. SPA-Fallback fuer
# react-router-Pfade (z.B. /reporting/mandates/<id>/report).
# W1-803-03 (Packaging-Smoke): in der PyInstaller-EXE zeigt __file__ in das
# Entpack-Verzeichnis (sys._MEIPASS), dessen Elternordner kein Repo ist -- der
# Mount fehlte daher in JEDER gepackten App (/reporting -> 404). Der Build
# bettet die Sub-App deshalb als ``reporting_dist`` in die EXE ein
# (ares-desktop/scripts/build-backend.js); der Quellbaum-Pfad bleibt Fallback.
_REPORTING_DIST_NAME = "reporting_dist"


class _NoSourceMapStaticFiles(StaticFiles):
    """H-220 / C-G1-14: Verteidigung in der Tiefe -- selbst wenn ein Build doch
    eine Source-Map (``*.map``) in die Assets legt, antwortet der Mount mit 404
    (deny), statt Originalquelltext auszuliefern. Primaere Sperren:
    vite.config.ts (sourcemap: false), release-check.js, build-backend.js."""

    def __init__(self, *args, deny_prefixes: tuple[str, ...] = (), **kwargs):
        super().__init__(*args, **kwargs)
        self._deny_prefixes = tuple(p.lower() for p in deny_prefixes)

    def lookup_path(self, path: str):
        # Windows loest "x.map." und "x.map::$DATA" auf dieselbe Datei auf.
        clean = path.replace("\\", "/").lstrip("/").lower()
        # Windows ignoriert abschliessende Punkte/Leerzeichen je Pfadsegment.
        clean = "/".join(segment.rstrip(". ") for segment in clean.split("/"))
        name = clean.rsplit("/", 1)[-1]
        if name.endswith(".map") or ":" in path:
            return "", None
        # Ersatzpruefung: im Browser-Hosting (/app) lag sonst der ganze Quellbaum
        # des Frontends offen, inkl. reporting/src aus einem Quell-Checkout.
        if any(clean.startswith(prefix) for prefix in self._deny_prefixes):
            return "", None
        return super().lookup_path(path)


def _resolve_reporting_dist() -> Path:
    source_tree = (
        Path(__file__).resolve().parent.parent
        / "ares-desktop" / "frontend" / "reporting" / "dist"
    )
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bundled = Path(str(meipass)) / _REPORTING_DIST_NAME
        if (bundled / "index.html").is_file():
            return bundled
    return source_tree


_REPORTING_DIST = _resolve_reporting_dist()
if _REPORTING_DIST.is_dir() and (_REPORTING_DIST / "index.html").is_file():
    # Assets unter /reporting/assets/ statisch — sonst SPA-Fallback.
    app.mount(
        "/reporting/assets",
        _NoSourceMapStaticFiles(directory=str(_REPORTING_DIST / "assets")),
        name="reporting_assets",
    )

    @app.get("/reporting", include_in_schema=False)
    @app.get("/reporting/{full_path:path}", include_in_schema=False)
    def reporting_spa_fallback(full_path: str = "") -> FileResponse:
        # react-router uebernimmt die Pfad-Aufloesung; wir liefern stets
        # die index.html. Asset-Pfade (.js/.css) sind oben gemountet und
        # werden nie hier landen.
        if full_path.startswith("assets/"):
            raise HTTPException(status_code=404)
        return FileResponse(_REPORTING_DIST / "index.html")
else:
    logger.warning(
        'Reporting-Dist nicht gefunden (%s) — Advisory-Report-Button '
        'wird ERR_CONNECTION_REFUSED zeigen. Build via: '
        '`cd ares-desktop/frontend/reporting && npm run build`.',
        _REPORTING_DIST,
    )


# ---------------------------------------------------------------------------
# Browser-Hosting (2026-06-10): Haupt-App ares.html ueber das Backend
# ausliefern (gated via settings.serve_main_frontend). Ein einzelner Host/
# Tunnel stellt so die komplette App im Browser bereit (Remote-Demo). Default
# AUS: Tier-1/Electron laedt die HTML weiterhin lokal via file://.
# Eintritts-URL: /app/ares.html  (relative Assets desktop-api.js /
# vendor/chart.min.js liegen daneben; das Frontend ruft die API same-origin).
# ---------------------------------------------------------------------------
_MAIN_FRONTEND_DIR = (
    Path(__file__).resolve().parent.parent / "ares-desktop" / "frontend"
)
if settings.serve_main_frontend and (_MAIN_FRONTEND_DIR / "ares.html").is_file():
    from fastapi.responses import RedirectResponse

    @app.get("/app", include_in_schema=False)
    def _main_app_entry() -> RedirectResponse:
        return RedirectResponse(url="/app/ares.html")

    app.mount(
        "/app",
        _NoSourceMapStaticFiles(
            directory=str(_MAIN_FRONTEND_DIR), html=False,
            # Die Reporting-App laeuft unter /reporting (nur gebautes dist).
            deny_prefixes=("reporting/", "node_modules/"),
        ),
        name="main_frontend",
    )
    logger.info("Browser-Hosting aktiv: Haupt-App unter /app/ares.html")


@app.get("/", tags=["Health"])
def health():
    return {
        "status": "ok",
        "app": settings.app_name,
        "version": effective_version(settings.app_version),
        "build_sha": build_sha(),
        "environment": settings.app_env,
        "host": settings.app_host,
        "port": settings.app_port,
        "allow_real_client_data": settings.allow_real_client_data,
        # KN-B / E2E2-10: "Foundation Case laden" nur anbieten, wenn verfuegbar.
        # K-30: im Mehrfirmenbetrieb gehoert der Demo-Systemfall dem
        # Plattformbetreiber -- im Kundenfluss der Firmen nicht anbieten.
        "foundation_example_available": (
            settings.foundation_example_available and installation_functions_scope() == "admin"
        ),
        # K-30: "operator" = Funktionen der ganzen Installation (Logs,
        # Sicherungen, Wartung) nur fuer den Plattformbetreiber.
        "installation_functions": installation_functions_scope(),
    }


def run() -> None:
    """Entry point for both local Python runs and the PyInstaller EXE."""
    uvicorn.run(
        app,
        host=settings.app_host,
        port=settings.app_port,
        reload=False,
        log_level=settings.log_level.lower(),
        # H-224 (Sicherheits-Vollaudit): uvicorns Zugriffsprotokoll schrieb
        # Pfade samt Query (u.a. ?token= des Kalender-Feeds) ungeschwaerzt nach
        # stdout (-> electron.log). Jede Anfrage protokolliert bereits
        # RequestContextMiddleware -- geschwaerzt und ohne Query.
        access_log=False,
        # K-13: uvicorn uebernimmt X-Forwarded-For/-Proto in der
        # Werkseinstellung von jeder lokalen Gegenstelle -- auf dem Desktop ist
        # das jeder Aufrufer (Login-Bremse umgehbar, Audit-IP faelschbar).
        # Die Auswertung liegt allein bei services.auth.extract_client_ip.
        proxy_headers=False,
    )


if __name__ == '__main__':
    # H-180 (EXE-01): Import-Selbsttest des gepackten Artefakts fuer den
    # Packaging-Smoke; startet keinen Server und oeffnet keine Datenbank.
    if '--self-test-imports' in sys.argv[1:]:
        import importlib  # dynamisch: kein Laufzeit-Import im Produktpfad (PyInstaller: hidden-import)

        sys.exit(importlib.import_module('packaging_selftest').main())
    # N-935-01 (H-187 Fixrunde 1): Strategie-Selbsttest fuer den Packaging-Smoke;
    # eigener Prozess mit temporaerer DB, kein Server, kein Kundendokument.
    if '--self-test-strategy' in sys.argv[1:]:
        import importlib  # dynamisch, wie oben (PyInstaller: hidden-import)

        sys.exit(importlib.import_module('packaging_selftest_strategy').main())
    run()
