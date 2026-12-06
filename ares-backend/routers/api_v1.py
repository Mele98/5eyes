"""H-226 B4a: versionierte Integrations-API ``/api/v1`` (nur Machine Principals).

B4a liefert nur die Selbstauskunft des angemeldeten Integrationsclients; sie
dient den Instituten als Einrichtungsprobe (Token, DPoP, Registrierung,
Mandant). Fachliche Lese-/Schreibbefehle folgen mit dem Integrationskernel
(B5) und rufen dieselben Fachservices wie die Oberflaeche auf.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from services.machine_auth import MachinePrincipal, machine_principal

router = APIRouter(prefix="/api/v1", tags=["integration"])


class MachinePrincipalOut(BaseModel):
    kind: str
    client_id: str
    tenant_id: str
    scopes: list[str]


@router.get("/principal", response_model=MachinePrincipalOut)
def read_principal(principal: MachinePrincipal = Depends(machine_principal)) -> MachinePrincipalOut:
    return MachinePrincipalOut(kind=principal.kind, client_id=principal.client_id,
                               tenant_id=principal.tenant_id, scopes=sorted(principal.scopes))
