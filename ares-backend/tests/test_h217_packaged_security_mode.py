"""H-217 C-G1-02/-03 (Paket SG1-A): sicherer Modus der gepackten EXE.

- Eine Linie: jede Sicherheitsregel folgt ``production_mode`` (app_env=production
  ODER gepackte EXE), dazu staging; keine Regel prueft mehr ``app_env`` roh.
- Installationsspezifischer JWT-Signaturschluessel: Erststart erzeugt 256 Bit
  Zufall in einer DPAPI-Ablage, spaetere Starts laden nur; ein SECRET_KEY aus
  Umgebung/.env wirkt in der EXE nie; jeder unsichere Zustand bricht typisiert ab.
- Gleichlauf der Startgruende Python/Desktop und Vertrag der Ablage mit dem
  Packaging-Smoke.
Die gepackte EXE wird ueber ``packaged=True`` bzw. ``sys.frozen`` simuliert; den
echten Lauf im Artefakt belegt der Packaging-Smoke (Koeder-Token, zweiter Start).
"""
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

import config
from config import (
    DEFAULT_SECRET_KEY,
    SECRET_KEY_STORE_ENTROPY,
    SECRET_KEY_STORE_MAGIC,
    SECRET_KEY_STORE_NAME,
    PackagedSecretKeyError,
    Settings,
    ensure_packaged_secret_key,
    require_packaged_secret_key,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_h187_exe_production_mode import FakeProtector  # noqa: E402


def _cfg(tmp_path: Path, **kw) -> Settings:
    return Settings(app_env="development", db_path=str(tmp_path / "data" / "ares.db"),
                    secret_key_file=str(tmp_path / "userData" / SECRET_KEY_STORE_NAME), **kw)


class _Unavailable(FakeProtector):
    @staticmethod
    def available() -> bool:
        return False


def test_source_mode_changes_nothing(tmp_path):
    cfg = _cfg(tmp_path)
    assert ensure_packaged_secret_key(cfg, packaged=False, protector=FakeProtector()) == "not-packaged"
    assert cfg.secret_key == DEFAULT_SECRET_KEY
    assert not (tmp_path / "userData" / SECRET_KEY_STORE_NAME).exists()


def test_first_start_generates_a_protected_key_then_every_start_loads_it(tmp_path):
    cfg, protector = _cfg(tmp_path), FakeProtector()
    assert ensure_packaged_secret_key(cfg, packaged=True, protector=protector) == "generated"
    key = cfg.secret_key
    assert re.fullmatch(r"[0-9a-f]{64}", key) and key != DEFAULT_SECRET_KEY
    raw = (tmp_path / "userData" / SECRET_KEY_STORE_NAME).read_bytes()
    assert raw.startswith(SECRET_KEY_STORE_MAGIC) and key.encode() not in raw
    again = _cfg(tmp_path)
    assert ensure_packaged_secret_key(again, packaged=True, protector=protector) == "loaded"
    assert again.secret_key == key
    other = _cfg(tmp_path / "zweite-installation")
    ensure_packaged_secret_key(other, packaged=True, protector=protector)
    assert other.secret_key != key  # installationsspezifisch


def test_secret_key_from_environment_never_wins_in_the_exe(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "koeder-" + "x" * 40)
    cfg = _cfg(tmp_path)
    assert cfg.secret_key.startswith("koeder-")  # Settings liest die Umgebung ...
    ensure_packaged_secret_key(cfg, packaged=True, protector=FakeProtector())
    assert not cfg.secret_key.startswith("koeder-")  # ... die EXE verwendet nur die Ablage
    assert re.fullmatch(r"[0-9a-f]{64}", cfg.secret_key)


@pytest.mark.parametrize("case,code", [
    ("no-location", "PACKAGED_SECRET_KEY_UNAVAILABLE"),
    ("foreign-format", "PACKAGED_SECRET_KEY_UNAVAILABLE"),
    ("undecryptable", "PACKAGED_SECRET_KEY_UNAVAILABLE"),
    ("short-key", "PACKAGED_SECRET_KEY_UNAVAILABLE"),
    ("no-dpapi", "PACKAGED_SECRET_KEY_STORE_CREATE_FAILED"),
])
def test_every_unsafe_state_refuses_with_a_typed_reason(tmp_path, case, code):
    store = tmp_path / "userData" / SECRET_KEY_STORE_NAME
    store.parent.mkdir(parents=True)
    protector = FakeProtector()
    cfg = _cfg(tmp_path)
    if case == "no-location":
        cfg.secret_key_file = ""
    elif case == "foreign-format":
        store.write_bytes(b"irgendwas")
    elif case == "undecryptable":
        store.write_bytes(SECRET_KEY_STORE_MAGIC + b"\x00\x01")
    elif case == "short-key":
        store.write_bytes(SECRET_KEY_STORE_MAGIC + protector.protect(b"abc", SECRET_KEY_STORE_ENTROPY))
    elif case == "no-dpapi":
        protector = _Unavailable()
    with pytest.raises(PackagedSecretKeyError) as exc:
        ensure_packaged_secret_key(cfg, packaged=True, protector=protector)
    assert exc.value.startup_reason_code == code
    assert cfg.secret_key == DEFAULT_SECRET_KEY  # nie ein halb gesetzter Schluessel
    assert str(tmp_path) not in str(exc.value)  # nie mit Pfad


def test_lifespan_gate_refuses_recorded_problem_or_missing_key():
    assert require_packaged_secret_key(packaged=False, state={}) == "not-packaged"
    with pytest.raises(PackagedSecretKeyError) as exc:
        require_packaged_secret_key(packaged=True, state={"problem": "x", "reason_code": "PACKAGED_SECRET_KEY_UNAVAILABLE"})
    assert exc.value.startup_reason_code == "PACKAGED_SECRET_KEY_UNAVAILABLE"
    good = Settings(app_env="development", secret_key="a" * 64)
    assert require_packaged_secret_key(good, packaged=True, state={"outcome": "loaded"}) == "loaded"
    for state, key in (({"outcome": None}, "a" * 64), ({"outcome": "loaded"}, DEFAULT_SECRET_KEY)):
        with pytest.raises(PackagedSecretKeyError):
            require_packaged_secret_key(Settings(app_env="development", secret_key=key), packaged=True, state=state)


# ------------------------------------------------------------------ eine Linie

def test_frozen_exe_applies_production_rules_regardless_of_app_env(monkeypatch):
    """Gepackt gilt Produktion auch bei APP_ENV=development aus der Umgebung."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("DESKTOP_LAUNCH_TOKEN", "a" * 64)  # H-224: setzt die EXE je Start
    with pytest.raises(ValueError, match="optimizer_mode=stochastic"):
        Settings(app_env="development", optimizer_mode="house_matrix")
    with pytest.raises(ValueError, match="1440"):
        Settings(app_env="development", access_token_expire_minutes=5000)
    with pytest.raises(ValueError, match="smtp_use_tls"):
        Settings(app_env="development", smtp_enabled=True, smtp_use_tls=False)
    # Schluessel/DB der EXE kommen nach der Konstruktion aus den Ablagen (eigene Gates)
    Settings(app_env="development")


def test_source_production_and_staging_rules_are_unchanged(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    with pytest.raises(ValueError, match="secret_key must be overridden"):
        Settings(app_env="staging")
    with pytest.raises(ValueError, match="at least 32"):
        Settings(app_env="staging", secret_key="kurz")
    with pytest.raises(ValueError, match="production requires PostgreSQL"):
        Settings(app_env="production", secret_key="s" * 40, cors_origins=["null"])
    Settings(app_env="development")  # Entwicklung bleibt frei


def test_validator_has_no_raw_app_env_production_checks():
    source = Path(config.__file__).read_text(encoding="utf-8")
    body = source[source.index("    def validate_security(self):"):source.index("settings = Settings()")]
    assert not re.findall(r"if\s+self\.app_env(?:\s+in\s+\{[^\n]+\}|\s*==\s*['\"]production['\"])", body)
    assert "self.production_mode" in body


# ------------------------------------------------------------------ Gleichlauf

def test_startup_reasons_and_store_contract_match_desktop_and_smoke():
    from core.startup_status import STARTUP_REASONS

    for code in ("PACKAGED_SECRET_KEY_UNAVAILABLE", "PACKAGED_SECRET_KEY_STORE_CREATE_FAILED"):
        assert code in STARTUP_REASONS
    main_js = (REPO_ROOT / "ares-desktop" / "main.js").read_text(encoding="utf-8")
    assert "'jwt-key.dpapi'" in main_js and "PACKAGED_SECRET_KEY_STORE_CREATE_FAILED: {" in main_js
    spec = importlib.util.spec_from_file_location("_smoke_h217", REPO_ROOT / "scripts" / "packaging_smoke.py")
    smoke = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(smoke)
    assert (smoke.SECRET_KEY_STORE_NAME, smoke.SECRET_KEY_STORE_MAGIC, smoke.SECRET_KEY_STORE_ENTROPY) == (
        SECRET_KEY_STORE_NAME, SECRET_KEY_STORE_MAGIC, SECRET_KEY_STORE_ENTROPY)


def test_smoke_decoy_token_check_accepts_only_the_real_signature():
    spec = importlib.util.spec_from_file_location("_smoke_h217b", REPO_ROOT / "scripts" / "packaging_smoke.py")
    smoke = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(smoke)
    import jwt

    token = jwt.encode({"sub": "u1"}, "echter-schluessel-" + "e" * 40, algorithm="HS256")
    assert smoke.resign_jwt(token, "echter-schluessel-" + "e" * 40) == token
    assert smoke.resign_jwt(token, smoke.SECRET_KEY_DECOY) != token
    calls = []

    def accepts_decoy(method, path, body=None, token=None):
        calls.append(token)
        return 200, {}, b"{}"

    with pytest.raises(smoke.SmokeError, match="SECRET_KEY aus der Umgebung"):
        smoke.run_secret_key_decoy_smoke(accepts_decoy, token)

    def correct(method, path, body=None, token_=None):
        return (200 if token_ == token else 401), {}, b"{}"

    smoke.run_secret_key_decoy_smoke(lambda m, p, b=None, t=None: correct(m, p, b, t), token)
