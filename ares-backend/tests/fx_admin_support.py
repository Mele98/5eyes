"""H285-10: Testhilfe -- Wechselkurse als Firmen-Admin setzen.

Seit H285-10 aendert nur ein Admin (bzw. Portfolio Management) einen
firmenweiten Kurs; der Berater bestaetigt nur unveraendert. Tests, deren
Beratungsstrecke als Berater laeuft (``app.dependency_overrides`` mit
``get_current_user``), setzen ihre Testkurse ueber diese Hilfe als Admin und
kehren danach zum Berater zurueck.
"""
from __future__ import annotations

from contextlib import contextmanager

from main import app
from models.users import User
from services.auth import get_current_user

FX_ADMIN = User(
    id="fx-admin-test", username="fx-admin-test", password_hash="x", full_name="FX Admin (Test)",
    role="admin", is_active=1, created_at="2026-12-14T00:00:00.000Z", updated_at="2026-12-14T00:00:00.000Z",
)


@contextmanager
def as_fx_admin():
    previous = app.dependency_overrides.get(get_current_user)
    app.dependency_overrides[get_current_user] = lambda: FX_ADMIN
    try:
        yield FX_ADMIN
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_current_user, None)
        else:
            app.dependency_overrides[get_current_user] = previous


def fx_put(api, *, json):
    """``PUT /fx-rates`` als Admin (Testkurse), danach wieder der Berater."""
    with as_fx_admin():
        return api.put("/fx-rates", json=json)
