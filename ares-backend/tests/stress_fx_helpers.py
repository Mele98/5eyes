"""H-306 Rest 1: Testhilfen fuer den Stress-Katalog in der Referenzwaehrung.

Seit die Stresszahlen mit den Kursen des Stresszeitraums in die
Referenzwaehrung umgerechnet werden (ohne Kurse: Szenario nicht ausgewiesen),
brauchen Tests der Katalog-Arithmetik bzw. der Kanaele (Pfad, Erholung,
Gate, Labels) Kurse. ``IDENTITY_FX`` und ``seed_flat_stress_fx`` liefern
unveraenderte Kurse (Kursverhaeltnis 1): die Zahlen entsprechen dann den
Katalogwerten, die Umrechnung selbst prueft tests/test_h306_bt_rest.py.
"""
from __future__ import annotations

import datetime
import uuid


class _IdentityFx:
    """Kursverhaeltnis 1 an allen Phasengrenzen (keine Waehrungswirkung)."""

    reference_currency = "CHF"
    model_release = None  # A1210-02: wie StressFx (ohne Datensatz: nicht freigegeben)

    def __init__(self):
        self.used: dict = {}

    def ratio(self, ccy: str, start: str, end: str) -> float:  # noqa: ARG002
        return 1.0

    def reference_stress_catalog(self):
        # wie StressFx: Referenzreihen-Zellen fuer das Optimierer-Panel (d1chf2)
        from services.backtest_stress import reference_stress_catalog
        return reference_stress_catalog(self.reference_currency, release=self.model_release)


IDENTITY_FX = _IdentityFx()


class _IdentityFxUsd(_IdentityFx):
    """d1chf2 (H-354 P2-D): Katalog-Arithmetik in der Katalogwaehrung.

    Fuer eine CHF-Referenz rechnet der Stress die Obligationen mit der
    Schweizer Reihe des Backtests (nur Jahre mit Wert, sonst «nicht
    berechnet»). Tests, die die Katalogwerte selbst pruefen, rechnen deshalb
    mit Referenz USD (= Katalogwaehrung) und Kursverhaeltnis 1."""

    reference_currency = "USD"


IDENTITY_FX_USD = _IdentityFxUsd()

# Szenarien, die fuer ein CHF-Mandat mit Obligationen ohne Schweizer Reihe
# «nicht berechnet» sind. d1chf3 (H-354 B-1): 2008/09 und Covid rechnen mit der
# kalibrierten Modellreihe (SNB); 2000-2002 (Kategorienrenditen erst ab
# 29.12.2000) und 1973/74 (vor den SNB-Tagesreihen) bleiben ohne Reihe.
CHF_BOND_UNBACKED_SCENARIOS = frozenset({"dotcom_2000_2002", "stagflation_1973_1974"})


def stress_window_dates() -> list[str]:
    from services.backtest_stress import _SCENARIOS, fx_windows

    return sorted({d for s in _SCENARIOS for window in fx_windows(s) for d in window})


def seed_flat_stress_fx(session, currencies=("USD", "EUR"), rate_x10000: int = 10000) -> None:
    """Kurse ``1 <ccy> = 1 CHF`` an allen Phasengrenzen des Katalogs. A1199-01:
    am unterjaehrigen Ereignistag (``stress_event_dates``) mit Status
    ``observed`` -- dort zaehlt nur eine eigene Beobachtung; die Jahresenden
    bleiben ohne Status (Altbestand, kalenderbasiert)."""
    from core.stress_catalog import stress_event_dates
    from models.snapshots import AssetClassFxHistory

    now = datetime.datetime.now(datetime.UTC).isoformat()
    events = set(stress_event_dates())
    for ccy in currencies:
        for d in stress_window_dates():
            session.add(AssetClassFxHistory(
                id=str(uuid.uuid4()), currency=ccy, price_date=d, rate_to_chf_x10000=rate_x10000,
                source="test:flat", created_at=now, updated_at=now,
                observation="observed" if d in events else None,
            ))
    session.flush()


def mark_event_days_observed(session_factory) -> None:
    """A1199-01: Testkurse am unterjaehrigen Katalog-Ereignistag als beobachtet
    markieren (wie der heutige Kursabgleich bzw. der Nachlauf); Jahresenden und
    amtliche Monatszeilen bleiben unveraendert."""
    from core.stress_catalog import stress_event_dates
    from models.snapshots import AssetClassFxHistory

    with session_factory() as s:
        for row in s.query(AssetClassFxHistory).filter(
                AssetClassFxHistory.price_date.in_(stress_event_dates()),
                AssetClassFxHistory.observation.is_(None)).all():
            row.observation = "observed"
        s.commit()


# h357b (Codex C-H357-04): ohne gueltige Freigabe der Modellreihe sind die
# Phasen, die nur sie traegt (2008/09, Covid Phase 1), im Kundenkanal «nicht
# berechnet: Modell nicht freigegeben» (STRESS_MODEL_NOT_RELEASED).
CHF_BOND_MODEL_UNRELEASED_SCENARIOS = frozenset({"global_financial_crisis_2008", "covid_2020"})

# A1210-02/03 (H-380): Freigabe als DB-Datensatz (zwei Benutzer-IDs, HMAC mit
# dem Installationsschluessel). Das ausgelieferte Paket hat fuer den
# Pruefzeitraum 2025 kein Modellfenster -> ohne Testpaket ist KEINE Freigabe
# moeglich (ehrlich, fail-closed). Tests mit freigegebener Reihe nutzen ein
# Testpaket = ausgeliefertes Paket + ein Fenster 2025 mit konstanter Rendite
# -0.10 % in allen acht Kategorien (Modell rund -10 bp, Referenz 2025 -10 bp).
VALIDATION_WINDOW = ("2024-12-31", "2025-12-31")
VALIDATION_YIELD = "-0.1"


def _validation_window(categories) -> dict:
    import calendar

    days = [VALIDATION_WINDOW[0]] + [f"2025-{m:02d}-{calendar.monthrange(2025, m)[1]:02d}" for m in range(1, 13)]
    return {"start": VALIDATION_WINDOW[0], "end": VALIDATION_WINDOW[1],
            "points": [{"date": d, "observed": {c: [d, VALIDATION_YIELD] for c in categories}} for d in days]}


def install_validation_package(monkeypatch, tmp_path):
    """Testpaket mit Pruefzeitraum 2025 als geladene Modellreihe (die reale
    Lade- und Kalibrierungspruefung laeuft darauf). Gibt das Modell zurueck."""
    import json

    from services.market_data import stress_bond_model as sbm

    data = json.loads(sbm._package_path().read_text(encoding="utf-8"))
    data["windows"].append(_validation_window(data["categories"]))
    path = tmp_path / "stress_model_bonds_chf.test.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    model, error = sbm._evaluate(path)
    assert model is not None, error
    monkeypatch.setattr(sbm, "STRESS_BOND_MODEL", model)
    install_validation_proposal(monkeypatch, tmp_path, model)
    return model


def install_validation_proposal(monkeypatch, tmp_path, model, validation_years=(2025,)):
    """H-389 (A1210b-11): der Pruefzeitraum eines Antrags ist an die
    Vorschlagsdatei gebunden -- fuer das Testpaket eine eigene Vorschlagsdatei
    (gleiches Schema wie config/stress_model_releases.json)."""
    import json

    from services.market_data import stress_bond_model as sbm

    shipped = json.loads(sbm._releases_path().read_text(encoding="utf-8"))
    proposal = {**shipped, "model_version": model["version"], "model_sha256": model["sha256"],
                "validation_years": list(validation_years)}
    path = tmp_path / "stress_model_releases.test.json"
    path.write_text(json.dumps(proposal, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    monkeypatch.setattr(sbm, "_releases_path", lambda: path)
    return path


def make_operator(db, email: str, role: str = "admin"):
    """Benutzer mit eigener ID (Betrieb der Installation im Einzelfirmenbetrieb)."""
    from models.users import User

    now = datetime.datetime(2027, 1, 2, 9, 0).isoformat()
    user = User(id=str(uuid.uuid4()), username=email, email=email, full_name=email.split("@")[0],
                password_hash="x", role=role, is_active=1, created_at=now, updated_at=now)
    db.add(user)
    db.commit()
    return user


def release_terms(model, validation_years=(2025,)) -> dict:
    from services.market_data.stress_bond_model import package_release_terms

    return package_release_terms(model["package_data"], model["sha256"], list(validation_years))


def record_stress_model_release(db, model, *, decided_on=None, approve=True):
    """Antrag (Person A) und Entscheid (Person B) ueber den Produktdienst;
    Entscheiddatum Standard = heute (Zuerich; Tests mit und ohne eingefrorene Uhr)."""
    from services.market_data.stress_bond_model import zurich_today
    from services.stress_model_release import decide_stress_model_release, propose_stress_model_release

    decided_on = decided_on or zurich_today().isoformat()

    author = make_operator(db, f"antrag-{uuid.uuid4().hex[:8]}@example.ch")
    approver = make_operator(db, f"freigabe-{uuid.uuid4().hex[:8]}@example.ch")
    row = propose_stress_model_release(db, author, committee="Anlagekomitee (Test)", decided_on=decided_on,
                                       decision_reference="ic-protokoll:IC-2027-001", terms=release_terms(model))
    db.commit()
    row = decide_stress_model_release(db, approver, row.id, approve=approve)
    db.commit()
    return row, author, approver


def release_db(tmp_path):
    """Eigene SQLite-Datei (nie die Live-DB) mit dem vollen Schema."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import main  # noqa: F401 - alle Tabellen registrieren (wie die App)
    from database import Base

    engine = create_engine(f"sqlite:///{tmp_path / 'stress_release.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    return engine, sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)


def install_stress_model_release(monkeypatch, tmp_path):
    """Gueltige Freigabe (Testpaket + echte Datensaetze in eigener DB).

    Kanaltests mit eigener Datenbank (Kurse, Mandate) lesen den Freigabestand
    aus DIESER Freigabe-DB: ``stress_model_release_status`` wird dafuer nur
    auf sie umgeleitet (die Pruefung selbst laeuft unveraendert bei jedem
    Lesen, ein Widerruf dort wirkt sofort). ``IDENTITY_FX`` traegt denselben
    Stand. Der Weg ueber die Kanal-DB selbst: tests/test_h357c_a1210_review.py."""
    import services.backtest_stress as bs
    import services.stress_model_release as smr

    model = install_validation_package(monkeypatch, tmp_path)
    engine, factory = release_db(tmp_path)
    db = factory()
    row, _a, _b = record_stress_model_release(db, model)
    real = smr.stress_model_release_status
    status = real(db)
    assert status["released"], status
    monkeypatch.setattr(bs, "stress_model_release_status", lambda _db=None, **kw: real(db, **kw))
    monkeypatch.setattr(_IdentityFx, "model_release", status)
    return {"db": db, "engine": engine, "row": row, "model": model, "status": status}


# Kundenkanal ohne Freigabe: Grund je nicht berechnetem CHF-Szenario mit Obligationen.
CHF_BOND_CUSTOMER_REASONS = {
    **{sid: "STRESS_REFERENCE_SERIES_MISSING" for sid in CHF_BOND_UNBACKED_SCENARIOS},
    **{sid: "STRESS_MODEL_NOT_RELEASED" for sid in CHF_BOND_MODEL_UNRELEASED_SCENARIOS},
}
