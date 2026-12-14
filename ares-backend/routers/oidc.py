"""H-226 B3a: Endpunkte des Unternehmens-Logins (OIDC, Authorization Code + PKCE).

* ``GET /auth/oidc/start``: Adresse des Identitaetsdienstes (JSON) fuer die
  Oberflaeche.
* ``GET /auth/oidc/callback``: Rueckkehr vom Identitaetsdienst; Antwort ist
  immer eine Weiterleitung auf ``oidc_post_login_path`` mit dem einmaligen
  Login-Code bzw. dem Sperrcode im URL-Fragment (nie im Pfad/Query, nie
  Autorisierungscode oder ID-Token; ``Referrer-Policy: no-referrer``).
* ``POST /auth/oidc/exchange``: Login-Code gegen die normale Ares-Sitzung.
"""
from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from config import settings
from core.reason_codes import DomainError
from database import get_db
from routers.auth import _extract_client_ip, _issue_token_response
from schemas.users import TokenResponse
from services import oidc_login

router = APIRouter(prefix="/auth/oidc", tags=["auth"])


class OidcStartOut(BaseModel):
    authorization_url: str


class OidcExchangeIn(BaseModel):
    login_code: str


def _back_to_app(fragment: str) -> RedirectResponse:
    base = str(settings.public_base_url or "").rstrip("/")
    response = RedirectResponse(f"{base}{settings.oidc_post_login_path}#{fragment}", status_code=303)
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/start", response_model=OidcStartOut)
def oidc_start(db: Session = Depends(get_db)) -> OidcStartOut:
    return OidcStartOut(authorization_url=oidc_login.start_login(db))


@router.get("/callback")
def oidc_callback(code: str = "", state: str = "", error: str = "", db: Session = Depends(get_db)):
    if error or not state:
        return _back_to_app("login_error=OIDC_STATE_INVALID")
    try:
        login_code = oidc_login.complete_callback(db, code=code, state=state)
    except DomainError as exc:
        db.rollback()
        return _back_to_app(f"login_error={quote(str(exc.reason_code))}")
    return _back_to_app(f"login_code={quote(login_code)}")


@router.post("/exchange", response_model=TokenResponse)
def oidc_exchange(body: OidcExchangeIn, request: Request, db: Session = Depends(get_db)):
    user = oidc_login.exchange_login_code(db, body.login_code, ip_address=_extract_client_ip(request))
    return _issue_token_response(user, db, request)
