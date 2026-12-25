"""H-226 B3a (ADR-016 E4): Unternehmens-Login ueber den Identitaetsdienst.

* ``user_identities``: Verknuepfung Benutzer <-> (Issuer, Subject) des
  Identitaetsdienstes. Die Zuordnung laeuft nur ueber dieses stabile Paar,
  nie ueber E-Mail oder Anzeigename (AC-05). Unveraenderlich: user_id,
  tenant_id, issuer, subject (Trigger).
* ``oidc_login_states``: kurzlebiger Anmeldevorgang (Hash von ``state``,
  ``nonce``, PKCE-Verifier) und danach der einmalige Login-Code (nur Hash),
  gemeinsam fuer alle Web-Replikate. Keine Tokens des Identitaetsdienstes.
"""
from __future__ import annotations

from sqlalchemy import DDL, Column, ForeignKey, Index, Integer, String, UniqueConstraint, event

from database import Base


class UserIdentity(Base):
    __tablename__ = "user_identities"

    id = Column(String, primary_key=True)
    user_id = Column(String, ForeignKey("users.id"), nullable=False)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False)
    issuer = Column(String, nullable=False)
    subject = Column(String, nullable=False)
    created_at = Column(String, nullable=False)
    last_login_at = Column(String)

    __table_args__ = (
        UniqueConstraint("issuer", "subject", name="uq_user_identities_issuer_subject"),
        Index("ix_user_identities_user", "user_id"),
    )


class OidcLoginState(Base):
    __tablename__ = "oidc_login_states"

    state_hash = Column(String, primary_key=True)
    nonce = Column(String, nullable=False)
    code_verifier = Column(String, nullable=False)
    expires_at = Column(Integer, nullable=False)
    consumed = Column(Integer, nullable=False, default=0)
    login_code_hash = Column(String, unique=True)
    login_code_expires_at = Column(Integer)
    user_id = Column(String)

    __table_args__ = (Index("ix_oidc_login_states_expires", "expires_at"),)


SQLITE_USER_IDENTITY_TRIGGERS = (
    "CREATE TRIGGER IF NOT EXISTS trg_user_identities_immutable "
    "BEFORE UPDATE ON user_identities FOR EACH ROW "
    "WHEN NEW.id IS NOT OLD.id OR NEW.user_id IS NOT OLD.user_id OR NEW.tenant_id IS NOT OLD.tenant_id "
    "OR NEW.issuer IS NOT OLD.issuer OR NEW.subject IS NOT OLD.subject "
    "BEGIN SELECT RAISE(ABORT, 'user_identities: link is immutable'); END",
)

for _ddl in SQLITE_USER_IDENTITY_TRIGGERS:
    event.listen(UserIdentity.__table__, "after_create", DDL(_ddl).execute_if(dialect="sqlite"))
