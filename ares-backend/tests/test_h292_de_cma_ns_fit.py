"""H-292 (Testumgebung 20.12.2026): DE-CMA aus der ECB-Zinskurve endete mit HTTP 500.

Ursache: fit_nelson_siegel() suchte lambda mit einem FESTEN Brent-Bracket
(0.1, 0.6, 2.0). scipy verlangt f(0.6) < f(0.1) und f(0.6) < f(2.0). Fuer die
echte Euro-Raum-AAA-Kurve vom 17.12.2026 (1J 2.97 %, 2J 2.97 %, 5J 2.96 %,
10J 3.21 %, 30J 3.60 %) liegt das Minimum bei lambda ~0.32, aber f(0.6) > f(0.1)
-> "Bracketing values ... do not fulfill this requirement" -> 500.
(Keine Einheiten-/NaN-Frage: die Punkte sind korrekt in bps.)

Fix: ist der Start-Bracket gueltig, bleibt der bisherige Pfad unveraendert;
sonst Gitter-Suche ueber den zulaessigen lambda-Bereich mit beschraenkter
Verfeinerung. Liefert der Fit kein belastbares Ergebnis (NaN/Inf, Minimum am
Bereichsrand), wirft er NelsonSiegelFitError; die Pipeline bricht dann
fail-closed mit CMA_YIELD_CURVE_FIT_FAILED (HTTP 422) ab, ohne Kandidat.

Die Methodikfrage NS-CURVE-QUOTE-NORMALIZATION-001 (Kurvenbasis) bleibt
unberuehrt (test_ns_curve_quote_basis_not_normalized.py, xfail strict).

Kein Netz: die ECB-Antworten sind als Fixture aufgezeichnet.
"""
from __future__ import annotations

import datetime
import json
import sys
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from database import Base, get_db  # noqa: E402
from main import app  # noqa: E402
import services.jurisdiction.data_pipeline as dp  # noqa: E402
from models.allocation import CapitalMarketAssumption  # noqa: E402
from models.tenant import Tenant  # noqa: E402
from models.users import User  # noqa: E402
from services.auth import get_current_user  # noqa: E402
from services.jurisdiction.de_seed import ensure_de_jurisdiction_seed  # noqa: E402
from services.market_data.macro.providers.ecb import ECBMacroProvider  # noqa: E402
from services.rates import nelson_siegel as ns  # noqa: E402
from services.rates.nelson_siegel import fit_nelson_siegel  # noqa: E402

# getattr: der Test soll ohne Fix ROT laufen (nicht an einem Importfehler scheitern).
NelsonSiegelFitError = getattr(ns, "NelsonSiegelFitError", type("_FehltOhneFix", (Exception,), {}))

FIXTURE = BACKEND_ROOT / "tests" / "fixtures" / "market_data" / "ecb_yc_aaa_2026-12-21.json"


class _ReplaySession:
    """Spielt die aufgezeichneten ECB-Antworten ab; jeder andere Abruf -> Fehler."""

    def __init__(self):
        self.responses = json.loads(FIXTURE.read_text(encoding="utf-8"))["responses"]

    def get(self, url, params=None, headers=None, timeout=None):
        prefix = "https://data-api.ecb.europa.eu/service/data/YC/"
        assert url.startswith(prefix), f"unerwarteter Netzzugriff: {url}"
        body = self.responses[url[len(prefix):]]

        class _Resp:
            status_code = 200

            @staticmethod
            def json():
                return body

        return _Resp()


@pytest.fixture()
def ecb_replay(monkeypatch):
    monkeypatch.setattr(dp, "_build_ecb_provider", lambda: ECBMacroProvider(session=_ReplaySession()))
    monkeypatch.setattr(dp, "fetch_equity_pe_proxy_with_provenance", lambda key: (None, {}))


def _real_points():
    points = dp.fetch_yield_curve_for_jurisdiction("DE")
    return (np.array([m for m, _ in points], dtype=np.float64),
            np.array([y for _, y in points], dtype=np.float64), points)


def test_recorded_ecb_curve_is_the_crashing_one(ecb_replay):
    maturities, yields_bps, points = _real_points()
    assert list(maturities) == [1.0, 2.0, 5.0, 10.0, 30.0]
    assert list(yields_bps) == [297.0, 297.0, 296.0, 321.0, 360.0]
    assert {p.observation_date for p in points} == {datetime.date(2026, 12, 17)}
    # Ursache belegt: der alte feste Bracket schliesst das Minimum nicht ein.
    rss = {lam: float(np.sum((fit_nelson_siegel(maturities, yields_bps, lambda_init=lam,
                                                lambda_fixed=True).yield_at(maturities)
                              - yields_bps) ** 2)) for lam in (0.1, 0.6, 2.0)}
    assert not (rss[0.6] < rss[0.1] and rss[0.6] < rss[2.0])


def test_fit_converges_on_real_ecb_curve(ecb_replay):
    maturities, yields_bps, _ = _real_points()
    curve = fit_nelson_siegel(maturities, yields_bps)
    assert 0.05 < curve.lambda_ < 5.0
    fitted = curve.yield_at(maturities)
    assert np.all(np.isfinite(fitted))
    assert float(np.max(np.abs(fitted - yields_bps))) < 10.0  # bps
    # Optimalitaet: kein Gitterpunkt passt besser als das gefundene lambda.
    def rss(lam):
        c = fit_nelson_siegel(maturities, yields_bps, lambda_init=lam, lambda_fixed=True)
        return float(np.sum((c.yield_at(maturities) - yields_bps) ** 2))
    best = rss(curve.lambda_)
    assert all(best <= rss(lam) + 1e-6 for lam in np.geomspace(0.06, 5.0, 60))


def test_valid_start_bracket_keeps_previous_result():
    """Regressionsschutz: wo der alte Bracket gueltig war, bleibt das Ergebnis gleich."""
    from scipy.optimize import minimize_scalar

    maturities = np.array([0.25, 1, 2, 5, 10, 30], dtype=np.float64)
    truth = ns.NelsonSiegelCurve(beta0_bps=400, beta1_bps=-150, beta2_bps=80, lambda_=0.55)
    yields_bps = truth.yield_at(maturities)
    curve = fit_nelson_siegel(maturities, yields_bps)

    def obj(lam):
        if lam <= 0.05 or lam > 5.0:
            return 1e20
        c = fit_nelson_siegel(maturities, yields_bps, lambda_init=lam, lambda_fixed=True)
        return float(np.sum((c.yield_at(maturities) - yields_bps) ** 2))

    old = minimize_scalar(obj, bracket=(0.1, 0.6, 2.0), method="brent", options={"xtol": 1e-6})
    assert curve.lambda_ == pytest.approx(float(old.x), abs=1e-9)


def test_non_finite_curve_is_a_typed_error():
    with pytest.raises(NelsonSiegelFitError):
        fit_nelson_siegel(np.array([1.0, 2.0, 5.0]), np.array([100.0, np.nan, 150.0]))


def test_minimum_at_lambda_bound_is_a_typed_error():
    def monotone(lam):
        return 1.0 / lam  # bestes lambda waere > 5 -> am Bereichsrand

    with pytest.raises(NelsonSiegelFitError, match="Rand"):
        getattr(ns, "_lambda_by_grid")(monotone, 0.6)


# ---------------------------------------------------------------------------
# Endpoint: 200 auf der echten Kurve, 422 mit Reason-Code statt 500
# ---------------------------------------------------------------------------


@pytest.fixture()
def client(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'h292_de.db'}",
                           connect_args={"check_same_thread": False})
    SF = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    now = datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")
    with SF() as s:
        s.add(Tenant(id="main", display_name="main", slug="main", hosting_tier="tier1",
                     license_status="active", is_active=1, created_at=now, updated_at=now))
        ensure_de_jurisdiction_seed(s)
        s.add(User(id="pm-a", username="pm-a", password_hash="h", full_name="PM A",
                   role="portfolio_management", is_active=1, tenant_id="main",
                   created_at=now, updated_at=now))
        s.commit()

    def override_db():
        with SF() as s:
            yield s

    user = User(id="pm-a", username="pm-a", password_hash="h", full_name="PM A",
                role="portfolio_management", is_active=1, tenant_id="main")
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        with TestClient(app, raise_server_exceptions=False) as c:
            yield c, SF
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def test_de_compute_candidate_with_real_ecb_curve_returns_200(client, ecb_replay):
    c, SF = client
    resp = c.post("/jurisdictions/DE/cma/compute-candidate")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["jurisdiction"] == "DE" and body["is_current"] == 0
    assert 250 <= body["bonds_home_ig_return_bps"] <= 350
    detail = json.loads(body["source_detail"])
    assert 0.05 < detail["yield_curve"]["nelson_siegel_fit"]["lambda_"] < 5.0


def test_de_compute_candidate_fit_failure_is_422_with_reason_code(client, ecb_replay, monkeypatch):
    c, SF = client

    def _no_fit(*_a, **_k):
        raise NelsonSiegelFitError("bestes lambda liegt am Rand")

    monkeypatch.setattr(dp, "fit_nelson_siegel", _no_fit)
    with SF() as s:
        before = s.query(CapitalMarketAssumption).count()
    resp = c.post("/jurisdictions/DE/cma/compute-candidate")
    assert resp.status_code == 422, resp.text
    detail = resp.json()["detail"]
    assert detail["reason_code"] == "CMA_YIELD_CURVE_FIT_FAILED"
    assert detail["jurisdiction"] == "DE"
    assert "lässt sich nicht kalibrieren" in detail["message"]
    with SF() as s:
        assert s.query(CapitalMarketAssumption).count() == before  # kein Kandidat
