"""Runtime configuration, read from environment variables.

All settings have safe defaults for local development except SECRET_KEY,
which must be set in production (the app refuses to start without it
when ENV=production).
"""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _dev_secret(folder: Path) -> str:
    """Development only: a random key generated once and kept next to the
    database (webapp_data/, which is git-ignored), so a restart does not
    sign everyone out. Production must set SECRET_KEY explicitly."""
    path = folder / ".dev_secret_key"
    try:
        if path.exists():
            key = path.read_text().strip()
            if len(key) >= 32:
                return key
        folder.mkdir(parents=True, exist_ok=True)
        key = secrets.token_urlsafe(48)
        path.write_text(key)
        try:
            path.chmod(0o600)
        except OSError:
            pass
        return key
    except OSError:
        return secrets.token_urlsafe(48)  # read-only location: per-process key


@dataclass(frozen=True)
class Settings:
    env: str
    secret_key: str
    database_path: Path
    cookie_secure: bool
    session_hours: int
    admin_email: str | None
    admin_password: str | None
    login_attempts_per_window: int
    login_window_seconds: int
    mc_workers: int = 1           # processes per Monte Carlo job (MC_WORKERS)
    hubspot_token: str | None = None   # HubSpot private-app token (HUBSPOT_TOKEN); unset = no CRM link
    hubspot_stage_map: str | None = None  # optional JSON {pipeline stage: HubSpot dealstage id} (HUBSPOT_STAGE_MAP)


def load_settings() -> Settings:
    env = os.environ.get("ENV", "development").lower()
    secret = os.environ.get("SECRET_KEY")
    db_path = Path(os.environ.get("DATABASE_PATH", "webapp_data/app.db"))
    if not secret:
        if env == "production":
            raise RuntimeError("SECRET_KEY must be set when ENV=production.")
        secret = _dev_secret(db_path.parent)
    return Settings(
        env=env,
        secret_key=secret,
        database_path=db_path,
        cookie_secure=_bool("COOKIE_SECURE", env == "production"),
        session_hours=int(os.environ.get("SESSION_HOURS", "12")),
        admin_email=os.environ.get("ADMIN_EMAIL"),
        admin_password=os.environ.get("ADMIN_PASSWORD"),
        login_attempts_per_window=int(os.environ.get("LOGIN_ATTEMPTS", "8")),
        login_window_seconds=int(os.environ.get("LOGIN_WINDOW_SECONDS", "900")),
        mc_workers=int(os.environ.get("MC_WORKERS", str(max(1, min(4, (os.cpu_count() or 2) - 1))))),
        hubspot_token=os.environ.get("HUBSPOT_TOKEN") or None,
        hubspot_stage_map=os.environ.get("HUBSPOT_STAGE_MAP") or None,
    )
