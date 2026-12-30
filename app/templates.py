"""Jinja2 template rendering."""

import hashlib
import tomllib
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from fastapi.templating import Jinja2Templates

from .config import maintenance_mode
from .db import utc_now

_package_dir = Path(__file__).parent
templates = Jinja2Templates(directory=str(_package_dir / "templates"))


def app_version() -> str:
    """The package's version (pyproject's [project] version) — the
    sidebar footer and /healthz surface it. The distribution metadata
    first (an installed deployment); the source tree's pyproject.toml
    is the fallback (the dev container runs from the working tree
    without an install)."""
    try:
        return version("industry")
    except PackageNotFoundError:
        try:
            data = tomllib.loads(
                (_package_dir.parent / "pyproject.toml").read_text(encoding="utf-8")
            )
            return str(data["project"]["version"])
        except (OSError, KeyError):
            return "unknown"


templates.env.globals["app_version"] = app_version


def portrait_url(character_id: int, size: int = 64) -> str:
    """Public character portrait — no API call required."""
    return f"https://images.evetech.net/characters/{character_id}/portrait?size={size}"


def corporation_logo_url(corporation_id: int, size: int = 64) -> str:
    """Public corporation logo — no API call required."""
    return f"https://images.evetech.net/corporations/{corporation_id}/logo?size={size}"


def type_icon_url(type_id: int, size: int = 32, kind: str = "icon") -> str:
    """Public type icon — no API call required. `kind` is the imageserver
    path segment: "icon" for regular types, but blueprints need their
    dedicated renders ("bp" originals, "bpc" copies) — the plain icon
    endpoint 400s on blueprint types."""
    return f"https://images.evetech.net/types/{type_id}/{kind}?size={size}"


# Image render URLs are usable directly from templates.
templates.env.globals["portrait_url"] = portrait_url
templates.env.globals["corporation_logo_url"] = corporation_logo_url
templates.env.globals["type_icon_url"] = type_icon_url

# Read-only maintenance banner: checked at render time (the marker
# toggles without a restart), like the lazy static version below.
templates.env.globals["maintenance_mode"] = maintenance_mode


def format_duration(seconds: int) -> str:
    """Seconds → the compact duration form (m / h / d) — the live
    run's readability call (2026-12-18): raw seconds under the hour
    read obtuse ("1793s to delivery"), so the minute is the floor
    unit; sub-minute values keep their seconds (job durations rarely
    go there, and the exactness is honest when they do)."""
    if seconds <= 0:
        return "—"
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{round(seconds / 60)}m"
    hours = seconds / 3600
    if hours < 48:
        value = f"{hours:.1f}".rstrip("0").rstrip(".")
        return f"{value} h"
    days = hours / 24
    value = f"{days:.1f}".rstrip("0").rstrip(".")
    return f"{value} d"


def format_isk(value: float | None) -> str:
    return "—" if value is None else f"{value:,.2f} Ƶ"


def format_isk_compact(value: float | None) -> str:
    """The stat-tile ISK form: exact below 10k (it fits the evenly
    sized tiles' 130px minimum content width), then EVE's K/M/B/T
    units with two decimals — the widest compact render stays well
    under that budget, so the value never wraps the tile no matter the
    chain's scale. The exact figure rides the tile's tooltip
    (format_isk)."""
    if value is None:
        return "—"
    magnitude = abs(value)
    if magnitude < 10_000:
        return format_isk(value)
    for threshold, unit in ((1e12, "T"), (1e9, "B"), (1e6, "M")):
        if magnitude >= threshold:
            return f"{value / threshold:,.2f} {unit} Ƶ"
    return f"{value / 1e3:,.2f} K Ƶ"


def format_qty(value: int | None) -> str:
    return "—" if value is None else f"{value:,}"


def format_m3(value: float | None) -> str:
    """The m³ form for the haul-sizing columns: two decimals, trailing
    zeros stripped (the 2026-12-14 field find — a fixed one-decimal
    form rounded Morphite's 0.56 to 0.6, and real volumes range from
    hundredths to millions). None renders the placeholder, the
    no-fabricated-numbers rule."""
    if value is None:
        return "—"
    return f"{value:,.2f}".rstrip("0").rstrip(".")


def format_rate(value: float | None) -> str:
    """The per-day pace form for the velocity columns: whole above 10,
    exact below (the 2026-12-30 Rens find — window-averaged honestly,
    a 1-trade month reads 0.03/day, and a zero-decimal form would
    have rounded it to "0/day" — no market; the old candle-average
    form inflated it to "1/day"). None renders the placeholder, the
    no-fabricated-numbers rule."""
    if value is None:
        return "—"
    if value >= 10:
        return f"{value:,.0f}"
    return f"{value:,.2f}".rstrip("0").rstrip(".")


def format_age(then: datetime | None) -> str:
    """A timestamp → the freshness form ("8 min ago") — sync and refresh
    stamps on the plans surfaces. None renders "never"."""
    if then is None:
        return "never"
    seconds = (utc_now() - then).total_seconds()
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 48 * 3600:
        return f"{seconds / 3600:.1f}".rstrip("0").rstrip(".") + " h ago"
    return f"{seconds / 86400:.1f}".rstrip("0").rstrip(".") + " d ago"


# Shared display formatters (the planner and plans pages).
templates.env.globals["format_duration"] = format_duration
templates.env.globals["format_isk"] = format_isk
templates.env.globals["format_isk_compact"] = format_isk_compact
templates.env.globals["format_qty"] = format_qty
templates.env.globals["format_m3"] = format_m3
templates.env.globals["format_rate"] = format_rate
templates.env.globals["format_age"] = format_age


def _static_version() -> str:
    """Cache-buster for /static assets: the newest file mtime, so edited
    stylesheets and scripts reload instead of serving from browser cache."""
    static_dir = _package_dir / "static"
    newest = max(path.stat().st_mtime for path in static_dir.iterdir() if path.is_file())
    return str(int(newest))


class _LazyStaticVersion:
    """Evaluates the cache-buster at render time, not import time: a
    stylesheet edited after the process started still gets a fresh ?v=
    (the startup-time value served a stale URL and browsers kept the
    cached file — the changes were on disk but never fetched)."""

    def __str__(self) -> str:
        return _static_version()


templates.env.globals["static_version"] = _LazyStaticVersion()


def dev_site_version() -> str:
    """Change token over the code, template, and static trees — the dev
    auto-refresh poller compares it (see DEV_AUTO_RELOAD and
    static/dev-reload.js). Called per render so template-only edits (no
    process restart) still change it."""
    entries = []
    for path in sorted(_package_dir.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        try:
            entries.append((str(path), path.stat().st_mtime_ns))
        except OSError:
            continue  # file vanished mid-walk
    return hashlib.sha1(repr(entries).encode()).hexdigest()[:16]


templates.env.globals["dev_site_version"] = dev_site_version
