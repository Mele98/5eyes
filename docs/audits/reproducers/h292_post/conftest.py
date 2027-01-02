"""H-292 Audit Backtesting/Benchmarking -- gemeinsame Reproducer-Fixtures.

Laufen gegen eine Ares-Backend-Arbeitskopie (Default: C:/tmp/audit-bt/ares-backend,
ueberschreibbar mit ARES_BACKEND). Jede Datenbank ist eine frische SQLite-Datei
in tmp_path -- nie die Live-DB.

Aufruf:  NPROC=0 bash /c/tmp/t.sh audit-bt /c/tmp/audit-bt-repro/
"""
from __future__ import annotations

import datetime
import os
import sys
import uuid
from pathlib import Path

import pytest

BACKEND = Path(os.environ.get("ARES_BACKEND", "C:/tmp/audit-bt/ares-backend"))
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import configure_mappers, sessionmaker  # noqa: E402

from database import Base  # noqa: E402
from models import (  # noqa: E402,F401
    allocation, clients, mandates, profiling, review, snapshots, tenant, users, wealth,
)

configure_mappers()

from models.allocation import CapitalMarketAssumption, OptimizerPolicy, TargetAllocation  # noqa: E402
from models.clients import Client  # noqa: E402
from models.mandates import Mandate  # noqa: E402
from models.snapshots import (  # noqa: E402
    AssetClassAnnualReturn, AssetClassFxHistory, AssetClassPriceHistory,
)
from models.users import User  # noqa: E402

DE = ("Aktien", "Obligationen", "Immobilien", "Alternative", "Liquiditaet")


def now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


@pytest.fixture()
def sf(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'repro.db'}",
                           connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SF = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    SF.engine = engine
    yield SF
    engine.dispose()


def seed_mandate(SF, *, weights=None, base_currency="CHF", advisory_wealth=500_000_00):
    """Mandat + Policy + aktive TargetAllocation. Liefert mandate_id."""
    w = weights or {"equities": 6000, "bonds": 3000, "real_estate": 500,
                    "alternatives": 0, "liquidity": 500}
    sfx = uuid.uuid4().hex[:6]
    adv, cid, mid, pid = f"adv-{sfx}", str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    t = now()
    with SF() as s:
        s.add(User(id=adv, username=adv, password_hash="h", full_name="Adv", role="advisor",
                   is_active=1, created_at=t, updated_at=t))
        s.add(Client(id=cid, client_number=f"C-{sfx}", first_name="T", last_name="BT",
                     advisor_id=adv, created_at=t, updated_at=t))
        s.add(Mandate(id=mid, client_id=cid, mandate_number=f"M-{sfx}",
                      mandate_type="Anlageberatung", opened_at=t, base_currency=base_currency,
                      created_at=t, updated_at=t))
        s.add(OptimizerPolicy(id=pid, policy_name="T", version=1, is_current=1, valid_from=t,
                              optimizer_engine="goal_based_v1", max_real_estate_bps=2000,
                              max_alternatives_bps=1000, min_liquidity_bps=0,
                              created_by=adv, created_at=t, updated_at=t))
        s.add(TargetAllocation(
            id=str(uuid.uuid4()), mandate_id=mid, version=1, is_current=1,
            target_equities_bps=w["equities"], target_bonds_bps=w["bonds"],
            target_real_estate_bps=w["real_estate"], target_alternatives_bps=w["alternatives"],
            target_liquidity_bps=w["liquidity"],
            band_equities_min_bps=0, band_equities_max_bps=10000,
            band_bonds_min_bps=0, band_bonds_max_bps=10000,
            band_real_estate_min_bps=0, band_real_estate_max_bps=10000,
            band_alternatives_min_bps=0, band_alternatives_max_bps=10000,
            band_liquidity_min_bps=0, band_liquidity_max_bps=10000,
            advisory_wealth_at_generation_rappen=advisory_wealth,
            policy_id=pid, set_by=adv, set_at=t, created_at=t, updated_at=t,
        ))
        s.commit()
    return mid


def seed_annual(SF, years_returns, *, source="backfill:URTH", sub=None):
    """years_returns: {year: {de_class_or_subkey: bps}}. sub=True -> Sub-Asset-Zeilen
    (Schluessel = Sub-Asset-Key, asset_class = Praefix vor '_')."""
    t = now()
    with SF() as s:
        for y, m in years_returns.items():
            for key, bps in m.items():
                if sub:
                    s.add(AssetClassAnnualReturn(id=str(uuid.uuid4()), year=y,
                          asset_class=key.split("_")[0], sub_asset_class=key,
                          return_bps=bps, source=source, created_at=t, updated_at=t))
                else:
                    s.add(AssetClassAnnualReturn(id=str(uuid.uuid4()), year=y, asset_class=key,
                          return_bps=bps, source=source, created_at=t, updated_at=t))
        s.commit()


def seed_daily(SF, prices_by_de, *, currency="USD", fx=None):
    """prices_by_de: {de: [(iso, close_rappen)]}; fx: [(iso, rate_x10000)] fuer currency."""
    t = now()
    with SF() as s:
        for de, pts in prices_by_de.items():
            for ds, close in pts:
                s.add(AssetClassPriceHistory(id=str(uuid.uuid4()), asset_class=de, price_date=ds,
                      close_rappen=close, currency=currency, source="t",
                      created_at=t, updated_at=t))
        for ds, rate in (fx or []):
            s.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency=currency, price_date=ds,
                  rate_to_chf_x10000=rate, source="t", created_at=t, updated_at=t))
        s.commit()


def seed_cma(SF, liquidity_return_bps=300):
    t = now()
    with SF() as s:
        s.add(CapitalMarketAssumption(id=str(uuid.uuid4()), valid_from=t, is_current=1,
              liquidity_return_bps=liquidity_return_bps, created_by="t",
              created_at=t, updated_at=t))
        s.commit()


def mandate(s, mid):
    return s.query(Mandate).filter(Mandate.id == mid).first()


def flowable_text(flowables) -> str:
    out = []
    for f in flowables:
        txt = getattr(f, "text", None)
        if txt:
            out.append(str(txt))
    return "\n".join(out)
