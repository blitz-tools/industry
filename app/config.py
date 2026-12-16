"""Application settings loaded from environment / .env."""

from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# EVE SSO v2 endpoints (overridable for tests).
SSO_BASE_URL = "https://login.eveonline.com"
ESI_BASE_URL = "https://esi.evetech.net/latest"

# Read-only maintenance mode: while this marker exists the app serves
# pages but stops writing — the background loops skip their ticks, ESI
# reads serve whatever the cache holds (expired data beats a locked
# database), and mutating requests (POSTs) answer 503 — so the database
# can be held exclusively for administrative work (backups, migrations,
# the SDE import) without stopping the app. Touch the file to enable,
# remove it to resume (checked live, no restart). Same shape as main's
# DEV_PAUSE_MARKER; lives here because the ESI layer, the loops, and
# the templates all read it and must not import the app factory.
MAINTENANCE_MARKER = Path(__file__).resolve().parent.parent / ".db-maintenance"


def maintenance_mode() -> bool:
    """True while the maintenance marker exists. Cheap (one stat) and
    checked live per call — render-time for the banner, per tick for
    the loops, per request for the write gate."""
    return MAINTENANCE_MARKER.exists()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    esi_client_id: str
    esi_client_secret: str
    esi_callback_url: str = "http://localhost:8000/auth/eve/callback"
    # NoDecode: env/dotenv values are space-separated, not JSON — the
    # validator below does the splitting.
    esi_scopes: Annotated[list[str], NoDecode] = ["publicData"]
    # ESI best practices: identify the app so CCP can make contact. Set this
    # in .env to include a real contact address for production use.
    esi_user_agent: str = "industry/0.1 (+https://github.com/blitz-tools/industry)"
    base_url: str = "http://localhost:8000"
    secret_key: str
    database_url: str = "sqlite+aiosqlite:///./industry.db"

    sso_base_url: str = SSO_BASE_URL
    esi_base_url: str = ESI_BASE_URL

    # Asset sync: background interval and page-render knobs.
    assets_sync_interval_minutes: int = 30
    # Jobs fast-path sync (#338): char-jobs + corp-jobs decoupled from
    # the assets pass — the #325 observation clock. ESI edge-caches the
    # jobs routes ~5 minutes, so this cadence asks exactly as often as
    # the answer can change; the heavyweight kinds (assets/container
    # contents — edge-cached ~1 hour) stay on the 30-minute pass.
    jobs_sync_interval_minutes: int = 5
    assets_page_size: int = 50
    # The ranked Capability table's page size (M12) — the snapshot
    # holds the whole buildable catalog, so the page reads a window.
    capability_page_size: int = 50
    # Public world-state syncs (cost indices, market prices): their own
    # background loop — the character-sync tick early-returns on an empty
    # roster, and public data must sync regardless. ETag revalidation
    # makes frequent ticks near-free.
    # The world tick at the orders cache timer's scale (the 2026-12-04
    # cadence retune): the ETag layer makes slow-cache families' extra
    # ticks zero-HTTP or 304 passes, so a fast tick is near-free.
    world_sync_interval_minutes: int = 5
    # Build-plan progress refresh (M6): the materialization tick over
    # non-abandoned plans — DB-only reads (availability, correlation,
    # delivery), so a shorter cadence than the asset sync is cheap.
    plans_refresh_interval_minutes: int = 5
    # SDE import source (python -m app.sde import): CCP's SDE-over-HTTP
    # API — a stable base URL whose /latest/ manifest pins the exact
    # release and per-table sha256 versions (#294).
    sde_base_url: str = "https://sde.evetech.net/tranquility"
    # Background SDE check cadence (admin section): the manifest's
    # per-table versions are compared at most this often; changed
    # tables stream and rebuild selectively.
    sde_check_interval_hours: int = 24
    # Restricted structures (ESI 403) are not retried for this many days —
    # every 403 burns ESI's error-limit budget.
    structure_retry_days: int = 7
    # Dev-only (set by compose.dev.yml): open browsers auto-refresh when
    # site files change. Never enable in production.
    dev_auto_reload: bool = False
    # The Balanced posture's profit-loss threshold (#378, the owner's
    # 2026-12-16 direction): the share of the plan's profit that
    # parallelism's extra upfront costs (per-job rounding deltas plus
    # new BPCs) may spend per node. Provisional at 5% — comfortably
    # above typical sync-to-sync market drift so it doesn't chase
    # noise, still a small slice of margin; validate against real
    # plans before treating it as pinned.
    balanced_profit_loss: float = 0.05

    @field_validator("esi_scopes", mode="before")
    @classmethod
    def _parse_scopes(cls, value: str | list[str]) -> list[str]:
        """Accept a space-separated scope string from the environment."""
        if isinstance(value, str):
            return value.split()
        return value

    @property
    def scopes_param(self) -> str:
        """Scopes as the space-separated string the SSO authorize URL expects."""
        return " ".join(self.esi_scopes)


@lru_cache
def get_settings() -> Settings:
    return Settings()
