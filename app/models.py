"""ORM models."""

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base, TimestampMixin, utc_now


class Character(Base, TimestampMixin):
    """An authorized EVE character and its current SSO tokens.

    One row per character, across any number of EVE accounts. Refresh-token
    rotation replaces the token set in place, so tokens live inline. A changed
    owner_hash means the character was transferred and old tokens are void.
    """

    __tablename__ = "characters"

    character_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    owner_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    scopes: Mapped[str] = mapped_column(Text, nullable=False)
    access_token: Mapped[str] = mapped_column(Text, nullable=False)
    access_token_expires_at: Mapped[datetime] = mapped_column(
        DateTime(), nullable=False, default=utc_now
    )
    refresh_token: Mapped[str] = mapped_column(Text, nullable=False)
    # Current corporation (public data, refreshed on roster renders) —
    # lets the assets page group by corporation without touching ESI.
    corporation_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # The single main character (single-user app): defines which
    # corporation the Corporation section targets. The main's tokens
    # authorize the corp-scoped ESI calls.
    is_main: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # M9's assignment-eligibility inputs: the roster's opt-out flag
    # (default on — today every rostered character is offered) and the
    # location sync's persisted current system (None until the
    # char-location kind first syncs; the remote-range check flags
    # unknown rather than assuming).
    available_for_assignment: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    current_system_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # The roster and dashboard's wallet figure, synced by the char-wallet
    # kind (2026-12-12: the roster/dashboard renders used to fetch it
    # live per view — the last render-time ESI in the app, retired with
    # this column). None = never synced (or needs re-auth).
    wallet_balance: Mapped[float | None] = mapped_column(Float, nullable=True)
    # The infosheet's alliance name, resolved by the same char-wallet
    # sync (public data, resolvable even mid-refresh).
    alliance_name: Mapped[str | None] = mapped_column(String(100), nullable=True)


class EsiCache(Base, TimestampMixin):
    """Cached ESI response body with its ETag, for If-None-Match revalidation.

    Rows are disposable derived data: pruning or dropping the table never
    loses anything the API can't resupply. Keyed by character (authenticated
    routes serve character-specific content at shared URLs), path, and
    canonical params JSON.
    """

    __tablename__ = "esi_cache"
    __table_args__ = (
        # #327's index: the opportunistic prune deletes on
        # updated_at < cutoff inside every cache store, and the table
        # carries multi-MB response bodies — without the index each
        # store full-scans it (the 2026-12-13 performance sweep's
        # sharpest background edge, ~40k stores/day on the orders
        # sweep alone).
        Index("ix_esi_cache_updated_at", "updated_at"),
    )

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    character_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    path: Mapped[str] = mapped_column(String(500), nullable=False)
    params_json: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    etag: Mapped[str | None] = mapped_column(String(255), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    last_modified: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    # Persisted response headers (JSON, lowercase names) worth surviving
    # a fresh-window hit — e.g. X-Pages for paginated endpoints.
    headers_json: Mapped[str | None] = mapped_column(Text, nullable=True)


class Asset(Base, TimestampMixin):
    """One asset item (or stack) owned by a character or corporation.

    Snapshot data synced from ESI's assets endpoint, replaced wholesale per
    owner on every successful sync. `parent_location_id` is the top-level
    station/structure the item sits in, resolved in memory at sync time —
    ESI reports contents of ships/containers against the container's
    item_id, and the denormalized parent keeps grouping and pagination as
    plain indexed lookups.
    """

    __tablename__ = "assets"
    __table_args__ = (
        Index(
            "ix_assets_owner_parent",
            "owner_type",
            "owner_id",
            "parent_location_id",
        ),
    )

    owner_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    item_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    type_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    quantity: Mapped[int] = mapped_column(nullable=False)
    location_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    location_flag: Mapped[str] = mapped_column(String(64), nullable=False)
    # "station" | "item" | "solar_system" as reported by ESI for location_id.
    location_type: Mapped[str] = mapped_column(String(16), nullable=False)
    parent_location_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    is_blueprint_copy: Mapped[bool] = mapped_column(Boolean, nullable=False)
    is_singleton: Mapped[bool] = mapped_column(Boolean, nullable=False)


class AssetSync(Base, TimestampMixin):
    """Last asset-sync outcome per owner, read by the assets page."""

    __tablename__ = "asset_syncs"

    owner_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # "ok" | "reauth" | "no-scope" | "error"; synced_at is the last attempt.
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    synced_at: Mapped[datetime] = mapped_column(
        DateTime(), nullable=False, default=utc_now
    )


class Blueprint(Base, TimestampMixin):
    """A blueprint owned by a character or corporation, synced from ESI's
    blueprints endpoints and replaced wholesale per owner. `runs` is -1
    for originals (unlimited); copies carry their remaining runs. ME/TE
    are ESI's integers (10 reads as 10%)."""

    __tablename__ = "blueprints"

    owner_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    item_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    type_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    location_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    location_flag: Mapped[str] = mapped_column(String(64), nullable=False)
    quantity: Mapped[int] = mapped_column(nullable=False)
    runs: Mapped[int | None] = mapped_column(nullable=True)
    material_efficiency: Mapped[int] = mapped_column(nullable=False)
    time_efficiency: Mapped[int] = mapped_column(nullable=False)


class Skill(Base, TimestampMixin):
    """One trained skill for a character, synced from ESI's skills endpoint
    and replaced wholesale per owner. The planner multiplies these against
    blueprint-required skills (M4 time math) and slot-count ceilings (M9);
    `trained_skill_level` is what was actually trained, while
    `active_skill_level` includes implant/booster effects."""

    __tablename__ = "skills"

    owner_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    skill_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    trained_skill_level: Mapped[int] = mapped_column(nullable=False)
    active_skill_level: Mapped[int] = mapped_column(nullable=False)
    skillpoints_in_skill: Mapped[int] = mapped_column(BigInteger, nullable=False)


class SkillQueue(Base, TimestampMixin):
    """One queued skill-level step for a character, synced from ESI's
    skill-queue endpoint and replaced wholesale per character (M13's
    training surface — queue-aware recommendations: a queued step
    reaching a requirement is "training", not a gap). Paused entries
    (an Omega-lapsed queue) carry no dates; `finished_level` is the
    level the step trains TO, so one skill spans several rows."""

    __tablename__ = "skill_queues"

    character_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    skill_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    finished_level: Mapped[int] = mapped_column(primary_key=True)
    queue_position: Mapped[int] = mapped_column(nullable=False)
    start_date: Mapped[datetime | None] = mapped_column(nullable=True)
    finish_date: Mapped[datetime | None] = mapped_column(nullable=True)
    level_start_sp: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True
    )
    level_end_sp: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True
    )


class IndustryJob(Base, TimestampMixin):
    """An industry job installed by a member of the owning character or
    corporation, synced from ESI's industry jobs endpoints. The activity
    and blueprint ids are what the planner will join against the SDE
    (M2); the statuses come back from ESI's include_completed view."""

    __tablename__ = "industry_jobs"

    owner_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    job_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    __table_args__ = (
        # #329's occupancy index: slot_occupancy filters installer_id IN +
        # status IN, and the PK is the owner triple — every slot read (each
        # schedule_plan, each tick) full-scanned the sync table otherwise.
        Index("ix_industry_jobs_installer_status", "installer_id", "status"),
    )
    installer_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    activity_id: Mapped[int] = mapped_column(nullable=False)
    blueprint_type_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    runs: Mapped[int] = mapped_column(nullable=False)
    successful_runs: Mapped[int | None] = mapped_column(nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    start_date: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    end_date: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    completed_date: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    station_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # ESI's output_location_id (issue #216 slice 3): where the job's
    # product lands. Null = unknown (older jobs, edge installs), never
    # a mismatch signal — the delivery-alignment read treats only a
    # non-null value that differs from the plan's pinned home as one.
    output_location_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class DataSync(Base, TimestampMixin):
    """Last sync outcome per data kind per owner, for kinds beyond assets
    (which have their own asset_syncs table): corporation blueprints and
    jobs, character blueprints, skills, and jobs, and future kinds
    (prices, …)."""

    __tablename__ = "data_syncs"

    kind: Mapped[str] = mapped_column(String(32), primary_key=True)
    owner_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # "ok" | "no-scope" | "no-roles" | "reauth" | "error"
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    synced_at: Mapped[datetime] = mapped_column(
        DateTime(), nullable=False, default=utc_now
    )


class RateLimitObservation(Base, TimestampMixin):
    """One ESI response's rate-control headers, verbatim (M15
    observability): the X-Ratelimit floating-window family and the legacy
    error-limit family, either, neither, or both — same tolerance as
    ESILimiter.observe. Append-only: interpretation (headroom, window
    sums) is the query layer's job (app.esi.telemetry), never the
    write's. `rate_limit` is ESI's compound "max/window" string
    ("150/15m"), stored exactly as sent. Buckets are per group + userID
    (app+character, or source IP for public gets), so owner_id — the
    bucket-key half this app can see — makes per-character bucket
    separation queryable."""

    __tablename__ = "rate_limit_observations"
    __table_args__ = (
        Index("ix_rlo_group_observed", "group", "observed_at"),
        Index("ix_rlo_observed", "observed_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(), nullable=False, default=utc_now
    )
    status_code: Mapped[int] = mapped_column(nullable=False)
    # X-Ratelimit-Group, the server's own string; null when the response
    # carried only the legacy error-limit family.
    group: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # X-Ratelimit-Limit VERBATIM — compound "150/15m", never an integer
    # on the wire; parsed (or degraded) at read time.
    rate_limit: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # X-Ratelimit-Remaining: tokens left in this bucket's window.
    rate_remaining: Mapped[int | None] = mapped_column(nullable=True)
    # X-Ratelimit-Used: tokens consumed by THIS single request (2XX=2,
    # 3XX=1, 4XX=5 with 429 exempt, 5XX=0) — per-request cost, NOT
    # cumulative window usage.
    rate_used: Mapped[int | None] = mapped_column(nullable=True)
    # X-Esi-Error-Limit-Remain / -Reset (reset = seconds-to-roll; the
    # legacy budget is global, not per group).
    error_limit_remain: Mapped[int | None] = mapped_column(nullable=True)
    error_limit_reset: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Client-side correlation, not server-said: which route and which
    # owner caused the request (0 = the public owner).
    path: Mapped[str] = mapped_column(String(500), nullable=False)
    owner_id: Mapped[int] = mapped_column(BigInteger, nullable=False)


class SyncRun(Base, TimestampMixin):
    """One sync attempt per kind per owner (M15 observability): the
    append-only history every sync kind writes — public, character, and
    corporation alike, the one stored dataset page-filtered views read
    (the subset rule). data_syncs/asset_syncs keep their last-outcome
    upsert roles for the pages that read them today; this table is the
    durable record with durations. Statuses are stored verbatim in the
    data_syncs/asset_syncs vocabulary ("ok" on success — the in-memory
    SyncOutcome's "synced" normalizes at the record boundary); display
    normalizes, storage never rewrites."""

    __tablename__ = "sync_runs"
    __table_args__ = (
        Index("ix_sync_runs_kind_owner", "kind", "owner_type", "owner_id", "started_at"),
        Index("ix_sync_runs_started", "started_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    owner_type: Mapped[str] = mapped_column(String(16), nullable=False)
    owner_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Verbatim per writer: "ok" | "error" | "reauth" | "no-scope" |
    # "no-roles".
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    # Wall-clock duration of the attempt; null only if measurement
    # itself failed (degrades to "—", never loses the row).
    duration_ms: Mapped[int | None] = mapped_column(nullable=True)
    item_count: Mapped[int | None] = mapped_column(nullable=True)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Run start; finish derives (started_at + duration_ms).
    started_at: Mapped[datetime] = mapped_column(
        DateTime(), nullable=False, default=utc_now
    )


class UniverseType(Base, TimestampMixin):
    """Resolved /universe/types/{id}/ data; effectively write-once."""

    __tablename__ = "universe_types"

    type_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    volume: Mapped[float | None] = mapped_column(Float, nullable=True)
    packaged_volume: Mapped[float | None] = mapped_column(Float, nullable=True)
    group_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class UniverseCorporation(Base, TimestampMixin):
    """Resolved /corporations/{id}/ names; refreshed by roster renders so
    ESI-free pages (assets) can label corporation groups."""

    __tablename__ = "universe_corporations"

    corporation_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)


class UniverseGroup(Base, TimestampMixin):
    """Resolved /universe/groups/{id}/ data: the group's name and the
    category it belongs to. Category names drive the asset type filter."""

    __tablename__ = "universe_groups"

    group_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    category_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class UniverseCategory(Base, TimestampMixin):
    """Resolved /universe/categories/{id}/ data; effectively write-once."""

    __tablename__ = "universe_categories"

    category_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)


class UniverseLocation(Base, TimestampMixin):
    """Resolved stations, structures, and solar systems.

    Structures ESI refuses (403 without docking access) are kept as
    `restricted` rows named "Structure #<id>" and not retried for
    `structure_retry_days` — 403s burn ESI's error-limit budget.
    """

    __tablename__ = "universe_locations"

    location_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # "station" | "structure" | "solar_system"
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    system_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    constellation_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    region_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    restricted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class UniverseRegion(Base, TimestampMixin):
    """Resolved region names; shared by many systems."""

    __tablename__ = "universe_regions"

    region_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)


class Structure(Base, TimestampMixin):
    """One physical facility in the M3 registry (user state). Split from
    its registrations so structure-level facts — name, type, system,
    the supercapital capability — never duplicate across a
    multi-registration structure's rows. Security derives from the
    system (ESI security_status, classified at save time) and is stored
    denormalized so planner queries stay join-free; hand-set only when
    no system is chosen. `location_id` ties an imported row back to the
    asset-sync sighting (partial-unique: one registry row per physical
    structure)."""

    __tablename__ = "structures"
    __table_args__ = (
        Index(
            "uq_structures_location",
            "location_id",
            unique=True,
            sqlite_where=text("location_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # Key into app.facilities.STRUCTURE_TYPES.
    structure_type: Mapped[str] = mapped_column(String(16), nullable=False)
    system_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # Denormalized display copy (ESI names systems at save time).
    system_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # "high" | "low" | "null" — derived from the system, hand-set only
    # without one; None = unknown.
    security_class: Mapped[str | None] = mapped_column(String(8), nullable=True)
    # Capability flag, structure-level (the Hel/Ragnarok pin): gates the
    # final hull job only. Validated on save — nullsec systems only.
    supercapital_assembly: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    # The Corporation Offices rate (the owner's 2026-12-20 ask): the
    # monthly cost of renting an office in this structure — a
    # record-only field for future monthly-expense tracking against
    # the hangars; nothing consumes it yet. ISK per month (NOT a
    # fraction — different units than the tax dials).
    office_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    # The asset-sync sighting this row imported from, when it did.
    location_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class StructureRig(Base, TimestampMixin):
    """One fitted rig on a structure (#436): the fitting-window read —
    at most three per structure, sharing one 400-point calibration
    budget, size-matched to the hull. The rig item is an SDE type id;
    its family, tier, effect bases, calibration cost, and security
    modifiers all derive from the SDE mirror at read time
    (app/facilities.py's decode — a CCP balance pass is an SDE
    re-import, never a code change). The reprocessing rigs fold into
    this same set (#436's follow-up): they occupy a real slot and
    calibrate against the same budget, and the Ore tab (#188) derives
    its yield tier from the fitted item. `position` is
    display order only — the fitting window has no slot semantics
    beyond capacity."""

    __tablename__ = "structure_rigs"
    __table_args__ = (
        UniqueConstraint("structure_id", "rig_type_id", name="uq_structure_rig"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    structure_id: Mapped[int] = mapped_column(
        ForeignKey("structures.id", ondelete="CASCADE"), nullable=False
    )
    # SDE type id of the Standup rig item (no FK — a sync mirror).
    rig_type_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class StructureService(Base, TimestampMixin):
    """One fitted service module on a structure (#436's review
    rounds): the fitting window's OTHER half — service slots
    carry no calibration, and the modules ENABLE capability
    rather than discounting it. The reactor services
    (Composite/Hybrid/Biochemical Reactor I) gate which reaction
    classes can install at a refinery; the Reprocessing Facility
    service carries the 50% reprocessing base itself (dogma 717 =
    0.5). The full catalog lives in facilities.SERVICE_CATALOG
    (engineering, processing, moon-drill, citadel, and FLEX
    modules — the fitting window's own set, hull-filtered per the
    SDE's group split)."""

    __tablename__ = "structure_services"
    __table_args__ = (
        UniqueConstraint(
            "structure_id", "service_type_id", name="uq_structure_service"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    structure_id: Mapped[int] = mapped_column(
        ForeignKey("structures.id", ondelete="CASCADE"), nullable=False
    )
    # SDE type id of the Standup service module (no FK — a sync
    # mirror).
    service_type_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class StructureTax(Base, TimestampMixin):
    """One tax DIAL on a structure (#436's tax-granularity rounds):
    the game sets some taxes per family or per lab activity —
    Manufacturing splits Standard/Capitals, reactions split by
    class, ME/TE research are their own dials — beside the standard
    per-activity rates the registrations carry. Keys come from
    facilities.TAX_DIALS; an unset dial falls back to its activity's
    registration rate (the research dials have no registration —
    record-only, the planner does not model research jobs)."""

    __tablename__ = "structure_taxes"
    __table_args__ = (
        UniqueConstraint("structure_id", "tax_key", name="uq_structure_tax"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    structure_id: Mapped[int] = mapped_column(
        ForeignKey("structures.id", ondelete="CASCADE"), nullable=False
    )
    # Key into app.facilities.TAX_DIALS.
    tax_key: Mapped[str] = mapped_column(String(16), nullable=False)
    # The rate as a fraction (0.0075 = 0.75%), like the registration
    # taxes; None = unset (the fallback applies).
    tax_rate: Mapped[float | None] = mapped_column(Float, nullable=True)


class StructureRegistration(Base, TimestampMixin):
    """One structure × activity registration (M3, rebuilt #436): the
    tax and default flag are per-activity dials, so they live here
    rather than on the structure. Exactly one default per activity is
    enforced by a partial unique index; setting a new default demotes
    the previous one in the save path (app/routes/structures.py). The
    pre-#436 single-tier rig columns (me_rig/te_rig) are gone — the
    fitted rig set lives in structure_rigs and every rig fact decodes
    from the SDE at read time."""

    __tablename__ = "structure_registrations"
    __table_args__ = (
        UniqueConstraint("structure_id", "activity", name="uq_structure_activity"),
        Index(
            "uq_registration_default",
            "activity",
            unique=True,
            sqlite_where=text("is_default = 1"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    structure_id: Mapped[int] = mapped_column(
        ForeignKey("structures.id", ondelete="CASCADE"), nullable=False
    )
    # Key into app.facilities.ACTIVITIES.
    activity: Mapped[str] = mapped_column(String(16), nullable=False)
    # Industry tax as a fraction (0.005 = 0.5%); None = NPC-set.
    tax_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class SyncHub(Base, TimestampMixin):
    """One synced market source (M15's sync_hubs, the band's one piece of
    user state): an NPC trade-hub region or a player-structure market.
    The five seed hubs arrive via ensure_seed_hubs (app/markets.py) —
    code-seeded, not migration-seeded, because tests build schema with
    create_all. Seeded hubs toggle enable/disable only; custom rows carry
    full CRUD. The planner's sell-side market selector reads the enabled
    set (the registry→selector pattern, structures' twin). `name` is a
    denormalized copy taken at add time (region/structure name); seed
    rows' hub-system labels are a constants-map lookup keyed by
    region_id. No FK on location_id — universe_locations is a sync
    mirror (the Structure.location_id pattern)."""

    __tablename__ = "sync_hubs"
    __table_args__ = (
        # One row per region / per structure, customs and seeds alike.
        Index(
            "uq_sync_hubs_region",
            "region_id",
            unique=True,
            sqlite_where=text("region_id IS NOT NULL"),
        ),
        Index(
            "uq_sync_hubs_location",
            "location_id",
            unique=True,
            sqlite_where=text("location_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # "region" | "structure" (keys into app.markets kinds).
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    region_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # The asset-sync structure sighting this row points at (structures).
    location_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Seed rows: the five trade hubs, toggle-only (never deleted).
    is_seed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class CostIndex(Base, TimestampMixin):
    """One system's industry cost index for one activity, verbatim from
    ESI's /industry/systems/ payload (M15's public sync band; M4's
    install-cost input). The activity string is ESI's own enum
    ("manufacturing", "reaction", …), stored verbatim — mapping to the
    registry's activity keys is a query-layer concern. Replaced wholesale
    on every sync."""

    __tablename__ = "cost_indices"

    system_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    activity: Mapped[str] = mapped_column(String(32), primary_key=True)
    cost_index: Mapped[float] = mapped_column(Float, nullable=False)


class MarketPrice(Base, TimestampMixin):
    """One type's global adjusted/average price, verbatim from ESI's
    /markets/prices/ payload (M15's public sync band). Either price can
    be absent — ESI omits average_price on ~2k types — so consumers
    (M4's install-cost base value) degrade rather than crash. Replaced
    wholesale on every sync."""

    __tablename__ = "market_prices"

    type_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    adjusted_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    average_price: Mapped[float | None] = mapped_column(Float, nullable=True)


class FwSystem(Base, TimestampMixin):
    """One Faction Warfare system, verbatim from the public
    /fw/systems/ list (the 2026-12-10 job-cost pin: structures in
    an FW system drop every industry job's gross cost 30% — planner.
    install_cost reads membership through facilities.fw_system_ids,
    never a curated flag, so a war-front flip re-reads on the next
    sync). Pinned from a live response 2026-12-10: 160 systems,
    keyed `solar_system_id`, `contested` the enum
    "uncontested"/"contested", owner/occupier the warring faction
    ids; not paginated. Replaced wholesale on every sync — absence
    from the list IS the fact that a system left the war."""

    __tablename__ = "fw_systems"

    system_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    owner_faction_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    occupier_faction_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    contested: Mapped[str | None] = mapped_column(String(16), nullable=True)
    victory_points: Mapped[int | None] = mapped_column(Integer, nullable=True)
    victory_points_threshold: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )


class Contract(Base, TimestampMixin):
    """One public-contract listing row, verbatim from ESI's
    /contracts/public/{region_id}/ payload (M15's contracts family).
    Live-verified 2026-12-01: the listing carries NO status field — it
    returns a region's open contracts only, so presence in this table
    is the outstanding signal and absence on the next listing pass is
    the prune (the sync never stores a status it cannot read).
    `items_fetched` is the items-once marker: item-exchange contents
    are immutable once issued, so /contracts/public/items/{id}/ runs a
    single time per candidate contract."""

    __tablename__ = "contracts"
    __table_args__ = (
        Index("ix_contracts_region", "region_id"),
        Index("ix_contracts_expired", "date_expired"),
    )

    contract_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    region_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # ESI's own contract-type enum ("item_exchange", "courier", ...).
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    volume: Mapped[float] = mapped_column(Float, nullable=False)
    price: Mapped[float] = mapped_column(Float, nullable=False)
    issuer_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    date_issued: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
    date_expired: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
    items_fetched: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class ContractItem(Base, TimestampMixin):
    """One contract-contents line, verbatim from ESI's
    /contracts/public/items/{contract_id}/ payload (M15's contracts
    family): the per-line BPC facts — is_blueprint_copy, runs, ME, TE —
    are what the BPC selection bias consumes. record_id is ESI's
    per-line key, so same-type multiples stay separate lines. No FK to
    contracts — both are sync mirrors pruned in one pass (the band's
    no-FK pattern)."""

    __tablename__ = "contract_items"
    __table_args__ = (
        Index("ix_contract_items_contract", "contract_id"),
        Index("ix_contract_items_type", "type_id"),
    )

    record_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    contract_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    type_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    quantity: Mapped[int] = mapped_column(nullable=False)
    is_blueprint_copy: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # False = a line the buyer must supply in exchange; a contract
    # whose wanted-type line is is_included=false never matches.
    is_included: Mapped[bool] = mapped_column(Boolean, nullable=False)
    runs: Mapped[int | None] = mapped_column(nullable=True)
    material_efficiency: Mapped[int | None] = mapped_column(nullable=True)
    time_efficiency: Mapped[int | None] = mapped_column(nullable=True)


class MarketOrder(Base, TimestampMixin):
    """One live market order, verbatim from ESI's
    /markets/{region_id}/orders/ payload (M15's orders family) or its
    character-scoped /markets/structures/{structure_id}/ twin (the
    structure-markets family — those rows carry region_id NULL and the
    structure's location_id; ESI order ids are game-global, so one
    table holds both sources and the sell-side selector reads the
    enabled set regardless of source — a synced structure inside a
    synced region delivers the same order to both families, and the
    inserts are conflict-tolerant: first writer wins, each family's
    replace cleaning only its own rows). Snapshot-replaced per region /
    per structure on every sync; the walk dedupes by order id because
    ESI's pagination over the live book is not snapshot-consistent (a
    mid-walk re-sort can repeat a row across pages). No `expires`
    column — ESI sends
    `duration` (days) and `issued`, and expiry is their sum: derived
    in query layers, never stored (the mirror philosophy)."""

    __tablename__ = "market_orders"
    __table_args__ = (
        Index("ix_market_orders_region", "region_id"),
        Index("ix_market_orders_type", "type_id"),
        Index("ix_market_orders_location", "location_id"),
    )

    order_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    region_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    type_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Absent on structure-market rows (the structures route doesn't
    # carry it, live-verified 2026-12-01) — the structure's system is
    # derivable via universe_locations, like the region.
    system_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    location_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    is_buy_order: Mapped[bool] = mapped_column(Boolean, nullable=False)
    price: Mapped[float] = mapped_column(Float, nullable=False)
    volume_remain: Mapped[int] = mapped_column(nullable=False)
    volume_total: Mapped[int] = mapped_column(nullable=False)
    min_volume: Mapped[int] = mapped_column(nullable=False)
    # ESI's own range enum ("region", "station", "solarsystem", "1".."40").
    range: Mapped[str] = mapped_column(String(16), nullable=False)
    issued: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
    # Days; expires = issued + duration (query-layer derivation).
    duration: Mapped[int] = mapped_column(nullable=False)


class CorpMarketOrder(Base, TimestampMixin):
    """One of the corporation's OWN live market orders, verbatim from
    /corporations/{id}/orders/ (#365's listed half) — the corp-scoped
    twin of the public book: the same game-global order ids, but with
    ownership attribution the public family can't give. Snapshot-
    replaced per owner per sync; the route returns only OPEN orders, so
    the table is the current presence, never history (the sold half's
    history lives in wallet_transactions).

    Live-verified 2026-12-15 (5 live rows): SELL rows omit
    `is_buy_order`, `escrow`, and `min_volume` entirely — the buy-only
    fields drop out server-side, so a missing `is_buy_order` key IS
    the sell answer and the buy-only columns read NULL. No `expires`
    column — expiry = issued + duration, derived in query layers (the
    mirror philosophy, market_orders' rule)."""

    __tablename__ = "corp_market_orders"
    __table_args__ = (
        Index(
            "ix_corp_market_orders_owner_type",
            "owner_type",
            "owner_id",
            "type_id",
        ),
    )

    owner_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    order_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    region_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    type_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    location_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    is_buy_order: Mapped[bool] = mapped_column(Boolean, nullable=False)
    price: Mapped[float] = mapped_column(Float, nullable=False)
    volume_remain: Mapped[int] = mapped_column(nullable=False)
    volume_total: Mapped[int] = mapped_column(nullable=False)
    # Buy-only fields (sell rows omit them — live-verified 2026-12-15).
    min_volume: Mapped[int | None] = mapped_column(nullable=True)
    escrow: Mapped[float | None] = mapped_column(Float, nullable=True)
    # ESI's own range enum ("region", "station", "solarsystem", "1".."40").
    range: Mapped[str] = mapped_column(String(16), nullable=False)
    issued: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
    # Days; expires = issued + duration (query-layer derivation).
    duration: Mapped[int] = mapped_column(nullable=False)
    # The corp-route-only fields: the placing character and the wallet
    # the order escrows/proceeds against.
    issued_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    wallet_division: Mapped[int | None] = mapped_column(nullable=True)


class MarketHistory(Base, TimestampMixin):
    """One region × type × day candle, verbatim from ESI's
    /markets/{region_id}/history/ payload (M15's history family).
    Append-only: rows insert-if-absent on the (region, type, date)
    key and are never rewritten or pruned by sync — windowing is a
    query-layer concern, never a sync-shape decision."""

    __tablename__ = "market_history"
    __table_args__ = (Index("ix_market_history_region_type", "region_id", "type_id"),)

    region_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    type_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    date: Mapped[date] = mapped_column(Date(), primary_key=True)
    average: Mapped[float] = mapped_column(Float, nullable=False)
    highest: Mapped[float] = mapped_column(Float, nullable=False)
    lowest: Mapped[float] = mapped_column(Float, nullable=False)
    order_count: Mapped[int] = mapped_column(nullable=False)
    # Daily traded volume: exceeds int32 on high-volume types
    # (live 2026-12-01: The Forge Tritanium at 6.4B/day).
    volume: Mapped[int] = mapped_column(BigInteger, nullable=False)


class MarketHistorySync(Base, TimestampMixin):
    """One region × type's history-fetch marker (the history family's
    batch scheduler state): synced_at advances on every fetch so the
    daily batch walks the whole traded set without stopped types
    crowding out active ones (a data-derived newest-date schedule
    would degenerate that way — stopped types never clear their need).
    Sync machinery like sync_runs, not consumer data."""

    __tablename__ = "market_history_syncs"

    region_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    type_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    synced_at: Mapped[datetime] = mapped_column(
        DateTime(), nullable=False, default=utc_now
    )


class FitPlan(Base, TimestampMixin):
    """The fit plan group (#277): one pasted EFT fit's decomposition as
    a durable entity — the campaign this issue originally proposed,
    now thin and load-bearing. The group pins the origin (the EFT
    text, the fit count, skip-ship) and the decomposition of record at
    export (targets, market-only rows, unknown names — the review
    snapshot), and owns nothing else: members are ordinary
    single-target build plans (`BuildPlan.fit_plan_id`) keeping their
    own lifecycle, waves, and tracking; the group's surfaces (the
    merged bill, the group waves, the member rollup) compose across
    the membership. `ship_type_id` is null when the header's ship name
    never resolved (the hull rides `unknown` in the pinned
    decomposition)."""

    __tablename__ = "fit_plans"

    id: Mapped[int] = mapped_column(primary_key=True)
    # "Thrasher — [NVY] Arty Thrasher ×10 fits" (the default shape;
    # the owner names at export like any plan).
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # The EFT header's fit name (may be empty).
    fit_name: Mapped[str] = mapped_column(String(200), nullable=False)
    ship_type_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # Denormalized so list surfaces render without SDE joins.
    ship_name: Mapped[str] = mapped_column(String(200), nullable=False)
    fit_count: Mapped[int] = mapped_column(nullable=False)
    skip_ship: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # The pinned EFT origin — Re-run's source of truth (the
    # decomposition of record beside it pins what actually exported).
    fit_text: Mapped[str] = mapped_column(Text, nullable=False)
    # The main's corporation at export — the pool key (BuildPlan's).
    corporation_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # The decomposition of record at export: {"targets": [...],
    # "market_only": [...], "unknown": [...]} — app/fitplans.py owns
    # the shape. The fit surfaces read this, never a re-decomposition
    # against a moved SDE.
    decomposition_json: Mapped[str] = mapped_column(Text, nullable=False)


class BuildPlan(Base, TimestampMixin):
    """One exported build plan (M6): a resolved chain snapshotted as the
    plan of record. Re-running the planner makes a NEW plan — snapshot
    columns are never mutated after export; only status, timestamps, and
    the materialized node columns move. Participant ids and facility
    facts are pinned at export (roster/registry changes never move an
    active plan); `source_query` is the planner URL the plan came from,
    the Re-run button's target. Progress refreshes are recorded on the
    row itself (refreshed_at/refresh_error) rather than in data_syncs —
    that table is for ESI syncs."""

    __tablename__ = "build_plans"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    target_type_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Denormalized so the plans list renders without SDE joins.
    target_name: Mapped[str] = mapped_column(String(200), nullable=False)
    units: Mapped[int] = mapped_column(nullable=False)
    # "draft" | "active" | "sales" | "finished" | "abandoned" |
    # "archived" (#387, owner direction of record 2026-12-16 — complete
    # is an ACTION, not a state): draft is unstarted; active tracks the
    # build; the complete action (the owner's ✓ or the tick observing
    # every job's timer expired — the in-game delivery may still be
    # pending) moves active → sales, where the sell-down tracks against
    # the target counts; sold out → finished (automatic — only final
    # ledger tagging remains); archived is the MANUAL retirement from
    # finished (no new tags, the record stays); abandoned releases the
    # tagged ledger entries and drops the job claims (never from
    # finished — once finished, only archive).
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    # The main's corporation at export — the office-pool key.
    corporation_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # Resolved participants at export (JSON rows: ids plus the time
    # readouts the draft detail renders) — roster changes never move a
    # plan.
    participants_json: Mapped[str] = mapped_column(Text, nullable=False)
    # The Material sources selection at export: null = the corp-side
    # default (every office hangar and container — personal hangars
    # out); a JSON list = the explicit source refs, the present-even-
    # empty sentinel included. Subsumes the old build_plan_containers
    # table: a container is one source kind among the refs.
    sources_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The per-facility staging-home claims at export (issue #244, the
    # per-facility generalization of #212's single claim): JSON
    # {activity key → container item id} over the claim kinds
    # (manufacturing, reactions) — the identity, never the name
    # (AssetName re-syncs each pass; an in-game rename only changes the
    # displayed label). The same container under several kinds of one
    # plan is legal; exclusivity is cross-plan. Holds while the plan is
    # draft or active; sales (the complete action) and abandoned
    # release it. Null: no claims
    # (pre-#244 exports carried one owned_container_item_id, migrated
    # to the plan-wide map — the id under every claim kind).
    owned_containers_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Activity key → pinned registration facts (JSON; null values where
    # no facility is registered for the activity).
    facilities_json: Mapped[str] = mapped_column(Text, nullable=False)
    me_override: Mapped[int | None] = mapped_column(nullable=True)
    te_override: Mapped[int | None] = mapped_column(nullable=True)
    # The /planner/plan query string the plan was exported from.
    source_query: Mapped[str] = mapped_column(Text, nullable=False)
    copy_seconds_per_run: Mapped[int | None] = mapped_column(nullable=True)
    copy_total_seconds: Mapped[int | None] = mapped_column(nullable=True)
    # The pinned copying registration (JSON, one facilities_json entry).
    copy_facility_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # ChainResult.cycles rendered shape (JSON; display-only).
    cycles_json: Mapped[str] = mapped_column(Text, nullable=False)
    # The pinned sell-side market at export (JSON: the hub's identity —
    # kind, region_id or location_id, name — never prices, which stay
    # live reads; the _facility_pin rule). Null: exported before the
    # pin or with no market enabled.
    market_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The pinned buy-side market beside it (issue #189: where materials
    # are sourced — verdict walks, raw-gap floors, invention inputs).
    # Same identity shape; null means the buy side follows the sell
    # pin (pre-split exports, or buy == sell at export).
    buy_market_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The invention overlays at export (M8: JSON keyed by blueprint
    # type id — run-pool arithmetic, attempts bought, expected inputs),
    # so the rendered plan's economics carries datacores, decryptors,
    # and relics. Null: exported before the pin.
    invention_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # #480: the corp contract the plan's output sells through — the
    # sold surfaces join its completion payment (the journal's
    # contract_price_payment_corp entries, context_id naming the
    # contract) as the contract half beside market sales. NO FK by
    # design: the synced contracts rows prune from the live listing,
    # and the association outlives the row — contract_units
    # snapshots the target type's quantity at association time so the
    # count never decays with the listing. Both null: no association,
    # the market half alone.
    contract_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    contract_units: Mapped[int | None] = mapped_column(nullable=True)
    # Set on the plan a Re-run fork replaced (the only auto-abandon
    # path; fresh exports never touch sibling plans).
    superseded_by_plan_id: Mapped[int | None] = mapped_column(
        ForeignKey("build_plans.id", ondelete="SET NULL"), nullable=True
    )
    # #277: the fit group this plan is a member of. NO FK by design
    # (the 0039/0060 house pattern for post-create build_plans columns
    # — SQLite batch mode, and the reference is a pin, not an edge):
    # a member outlives its group, and a dangling id reads as "no
    # group" at every join.
    fit_plan_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # The assignment engine's distribution posture at export (M9 9b,
    # #378's three positions): "throughput" | "balanced" |
    # "efficiency" (the slider's Throughput/Balanced/Profit names) —
    # the suggestion the per-node assignment rows below snapshot, and
    # the profit-loss threshold the shape calculator enforced
    # (app/shapes.mode_threshold).
    assignment_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="throughput"
    )
    # The wave scheduler's login window in hours (M9 9c): installs
    # snap to this grid, a fact of the plan of record — the proof-outs'
    # 6h default keeps pre-existing plans reading unchanged.
    window_hours: Mapped[int] = mapped_column(nullable=False, default=6)
    # The buy composition (#503, owner direction 2026-12-24): minerals
    # arrive as compressed ore ("ore", the default — the 2026-12-10
    # export default, now a plan fact) or as raw minerals ("raw", the
    # explicit opt-out). The Overview composes the plan's bill from
    # it, so the purchase list matches the plan's own buy list.
    ore_minerals: Mapped[str] = mapped_column(String(8), nullable=False, default="ore")
    # The pinned refining context while the composition reads ore (the
    # write-through pinning call): the OreView fields as JSON —
    # participant, refinery, implant, strategy, excluded families,
    # rare class. NULL = the default context (most-trained refiner,
    # the registry's default refinery, min-cost, no exclusions).
    ore_context_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    refreshed_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    refresh_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The proactive ladder flag (#203): the chain's max-days-saved
    # rung at the plan's own count, pricing-free, maintained by the
    # refresh so the pool's drift keeps it honest. NULL: no rung saves
    # anything (or the target left the catalog) — the flag simply
    # renders nowhere.
    ladder_days_saved: Mapped[float | None] = mapped_column(Float(), nullable=True)
    ladder_blueprint_type_id: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True
    )
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    # #542's approval stamp: the moment the plan settled (draft →
    # approved) — the tagging window's floor (purchases before it are
    # never offered). Cleared on Unapprove (no second job, unlike
    # activated_at's never-activated marker); plans that activated
    # directly stay NULL and coalesce to created_at.
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    # When the complete ACTION fired (active → sales — the build done,
    # timers expired or the owner's manual close-out; the in-game
    # delivery may still be pending).
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    # When the sell-down sold out (sales → finished, automatic).
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    abandoned_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    # When the plan entered the archived retirement (cleared on
    # unarchive — it stamps the CURRENT archived state, not history).
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    # The P&L snapshot pinned at abandon time (#387's pickup call: the
    # curated tags RELEASE — freeing the entries for re-tagging
    # elsewhere — but the abandoned record still reads total expenses
    # vs realized gains; the owner's words). JSON of the realized
    # ledger's totals; NULL when the plan was never abandoned (or was
    # abandoned before the snapshot existed).
    abandoned_pnl_json: Mapped[str | None] = mapped_column(Text, nullable=True)


class BuildPlanNode(Base, TimestampMixin):
    """One buildable node of an exported plan (M6) — the chain resolver's
    (type, phase) unit. Everything the detail page renders is snapshotted
    here (columns for measured facts, JSON for display blobs) so pages
    stay DB-pure; the materialized columns (available/delivered/running/
    state) are written only by the refresh tick, never recomputed on
    render. `sourcing` is the one mutable snapshot column — the
    Purchase⇄Build marking amends it in place."""

    __tablename__ = "build_plan_nodes"
    __table_args__ = (
        UniqueConstraint("plan_id", "phase", "type_id", name="uq_plan_node_phase_type"),
        Index("ix_build_plan_nodes_plan_phase", "plan_id", "phase"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[int] = mapped_column(
        ForeignKey("build_plans.id", ondelete="CASCADE"), nullable=False
    )
    phase: Mapped[int] = mapped_column(nullable=False)
    type_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # invGroups name — the phase display-name material.
    group_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    qty: Mapped[int] = mapped_column(nullable=False)
    runs: Mapped[int] = mapped_column(nullable=False)
    jobs: Mapped[int] = mapped_column(nullable=False)
    activity_id: Mapped[int] = mapped_column(nullable=False)
    blueprint_type_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    blueprint_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    products_per_run: Mapped[int] = mapped_column(nullable=False)
    max_production_limit: Mapped[int | None] = mapped_column(nullable=True)
    is_target: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Calc snapshot (export-time blueprint selection and facility math).
    me: Mapped[int] = mapped_column(nullable=False)
    te: Mapped[int] = mapped_column(nullable=False)
    has_original: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    bpc_pool_runs: Mapped[int | None] = mapped_column(nullable=True)
    # The blueprint type's demanded runs aggregated across the chain
    # (issue #219: a recurring commodity's phases draw one copy pool —
    # the runs-short comparison reads the aggregate). Null: an original
    # is owned (unlimited).
    bp_demand_runs: Mapped[int | None] = mapped_column(nullable=True)
    blueprint_owner_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    blueprint_location_name: Mapped[str | None] = mapped_column(
        String(200), nullable=True
    )
    job_seconds: Mapped[int] = mapped_column(nullable=False)
    total_seconds: Mapped[int] = mapped_column(nullable=False)
    install_json: Mapped[str] = mapped_column(Text, nullable=False)
    # Export-time skill-gate fact (the plan is a pinned document — a
    # later-trained skill doesn't clear it until Re-run).
    holds_gate: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # [{skill_id, name, level}] — feeds the roster eligibility flag, M9.
    skills_json: Mapped[str] = mapped_column(Text, nullable=False)
    # The PlanMaterial list — purchase-marking's raw-math input and the
    # multibuy source.
    materials_json: Mapped[str] = mapped_column(Text, nullable=False)
    # "build" | "purchase" — the marking, amended in place.
    sourcing: Mapped[str] = mapped_column(String(8), nullable=False, default="build")
    # Materialized by the refresh tick (never on render).
    available_qty: Mapped[int] = mapped_column(nullable=False, default=0)
    delivered_qty: Mapped[int] = mapped_column(nullable=False, default=0)
    running_qty: Mapped[int] = mapped_column(nullable=False, default=0)
    # "missing" | "ready" | "running" | "deliver" | "complete"
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="missing")
    state_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)


class BuildPlanAssignment(Base, TimestampMixin):
    """One character's share of one plan node (M9 9b): the assignment
    engine's suggestion as tuned on the calculated page and snapshotted
    at export — jobs, total runs, and the run-size mix (the n×r BPC
    notation) — so the plan of record says who builds what and 9c's
    install lists read it directly. Never mutated after export; a
    Re-run re-derives the whole set."""

    __tablename__ = "build_plan_assignments"
    __table_args__ = (
        UniqueConstraint("node_id", "character_id", name="uq_plan_assignment_node_char"),
        Index("ix_build_plan_assignments_plan", "plan_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[int] = mapped_column(
        ForeignKey("build_plans.id", ondelete="CASCADE"), nullable=False
    )
    node_id: Mapped[int] = mapped_column(
        ForeignKey("build_plan_nodes.id", ondelete="CASCADE"), nullable=False
    )
    character_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    jobs: Mapped[int] = mapped_column(nullable=False)
    runs: Mapped[int] = mapped_column(nullable=False)
    # JSON list, descending (the even-split sizes the engine dealt).
    run_sizes_json: Mapped[str] = mapped_column(Text, nullable=False)


class BuildPlanMaterial(Base, TimestampMixin):
    """One acquisition line of an exported plan (M6): a raw terminator of
    the chain, or a purchase line added for a node marked Purchase.
    `required_qty` is amended in place by marking — recomputed from the
    nodes' materials_json (snapshot total minus purchase-marked demands),
    so the amend is lossless and un-marking is symmetric."""

    __tablename__ = "build_plan_materials"

    plan_id: Mapped[int] = mapped_column(
        ForeignKey("build_plans.id", ondelete="CASCADE"), primary_key=True
    )
    type_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    category_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    group_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # True on rows added for purchase-marked nodes (the commodity being
    # bought, not built).
    is_purchase_line: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    required_qty: Mapped[int] = mapped_column(nullable=False)
    # The curated acquire-via label, snapshotted at export.
    acquire_via: Mapped[str | None] = mapped_column(String(64), nullable=True)
    available_qty: Mapped[int] = mapped_column(nullable=False, default=0)


class BuildPlanJob(Base, TimestampMixin):
    """One industry-job-to-plan-node correlation (M6), written by the
    refresh tick from the heuristic matcher (blueprint + activity +
    location; the endpoint carries no plan reference). Rewritten
    wholesale per tick. The unique constraint on the industry_jobs key
    is global — one job claims into at most one plan across all plans
    (the concurrent-plan false-positive guard). `pinned` (#561, the
    ledger-style manual link): a claim the diff-rewrite PRESERVES and
    the matcher never re-decides — the human override of the gates
    (the pre-export install the date gate rejects by design); the
    matcher's fresh claims drop any job a pin holds, so the pin is
    authoritative for as long as it stands."""

    __tablename__ = "build_plan_jobs"
    __table_args__ = (
        UniqueConstraint("owner_type", "owner_id", "job_id", name="uq_plan_job_claim"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[int] = mapped_column(
        ForeignKey("build_plans.id", ondelete="CASCADE"), nullable=False
    )
    node_id: Mapped[int] = mapped_column(
        ForeignKey("build_plan_nodes.id", ondelete="CASCADE"), nullable=False
    )
    owner_type: Mapped[str] = mapped_column(String(16), nullable=False)
    owner_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    job_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    pinned: Mapped[bool] = mapped_column(default=False, nullable=False)


class BuildPlanFee(Base, TimestampMixin):
    """One captured job-fee expense (#394, owner direction 2026-12-17):
    the wallet's fee entry for an industry job a plan claimed, written
    once by the capture pass and never re-derived — the durable half of
    the realized ledger's install costs. The live claims join the
    capture reads holds draft/active plans only (its diff-rewrite drops
    everything else), so the association would go dark at completion
    exactly when the money-forward surfaces need it; the captured row
    keeps it. The unique constraint IS the entry: one wallet row
    captures once — a claim that later moves re-associates nothing,
    because the job executed against the plan that claimed it at
    capture time (the owner's "capture when the job is executed").
    The one exception (owner direction 2026-12-23, the live plan-7
    case): the output-location signal — the job's own synced delivery
    into a plan's claimed home container — MAY re-attribute a capture
    the heuristic walk mis-attributed (two overlapping plans of one
    target type). The durable job fact outranks the heuristic; the
    heuristic itself still never moves a capture."""

    __tablename__ = "build_plan_fees"
    __table_args__ = (
        UniqueConstraint(
            "wallet_owner_type",
            "wallet_owner_id",
            "division",
            "entry_id",
            name="uq_plan_fee_entry",
        ),
        Index("ix_build_plan_fees_plan", "plan_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[int] = mapped_column(
        ForeignKey("build_plans.id", ondelete="CASCADE"), nullable=False
    )
    node_id: Mapped[int] = mapped_column(
        ForeignKey("build_plan_nodes.id", ondelete="CASCADE"), nullable=False
    )
    job_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # The wallet row's own key — the fee's association never re-tags.
    wallet_owner_type: Mapped[str] = mapped_column(String(16), nullable=False)
    wallet_owner_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    division: Mapped[int] = mapped_column(nullable=False)
    entry_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    date: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
    ref_type: Mapped[str] = mapped_column(String(64), nullable=False)
    amount: Mapped[float] = mapped_column(nullable=False)


class BuildPlanNotification(Base, TimestampMixin):
    """One in-app plan notification (M9's lifecycle variant): the
    boundary-event nudge the refresh tick writes when a wave's
    deliveries land (the wave model's point — the next installs go in)
    and the plan's terminal completion notice. `wave_index` names the
    landed wave (0 for the kind that carries none); the unique
    constraint IS the quiet rule — one notification per plan per wave,
    never historical noise, and wave renumbering after a re-derivation
    can only re-notify a number, never duplicate one. `payload_json`
    is display-only slots (jobs landed, whose they were, the next
    install point); `read_at` marks the owner's dismissal."""

    __tablename__ = "build_plan_notifications"
    __table_args__ = (
        UniqueConstraint("plan_id", "kind", "wave_index", name="uq_plan_notification"),
        Index("ix_build_plan_notifications_plan", "plan_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[int] = mapped_column(
        ForeignKey("build_plans.id", ondelete="CASCADE"), nullable=False
    )
    # "wave_ready" | "complete" | "sold_out"
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    wave_index: Mapped[int] = mapped_column(nullable=False, default=0)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)


class BuildPlanMarketReading(Base, TimestampMixin):
    """One sell-side reading on a plan (M9's lifecycle variant): the
    at-calculation pin written at export and the boundary re-checks
    written when a wave's deliveries land — the drift trail the Market
    panel's profit readout deltas against (the estimate counts the
    total bill; wallet reconciliation is M16's ledger, never this
    table). `wave_index` is the boundary's wave (NULL for the
    calculation pin); every value is NULL-safe — a reading with no
    resolvable market never writes at all."""

    __tablename__ = "build_plan_market_readings"
    __table_args__ = (Index("ix_build_plan_market_readings_plan", "plan_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[int] = mapped_column(
        ForeignKey("build_plans.id", ondelete="CASCADE"), nullable=False
    )
    # "calculation" | "boundary"
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    wave_index: Mapped[int | None] = mapped_column(nullable=True)
    sell_value: Mapped[float | None] = mapped_column(nullable=True)
    sell_per: Mapped[float | None] = mapped_column(nullable=True)
    profit: Mapped[float | None] = mapped_column(nullable=True)


class BuildPlanInventionBatch(Base, TimestampMixin):
    """One invention batch of a plan's retry loop (M9's lifecycle
    variant, slice 2): the export purchase (sequence 1, created lazily
    at the loop's first pass), the re-arms the tick arms when a settled
    batch under-delivers (memoryless — sized to the remaining need at
    the confidence target), and owner-installed batches that appear
    outside any proposal. The row's jobs are the SYNCED industry_jobs
    that started at or after its boundary; a settled batch's job set is
    frozen (`job_keys_json`) — later installs form their own batch,
    never reopen history. The proposal is advisory (`attempts`);
    `attempts_installed` is reality."""

    __tablename__ = "build_plan_invention_batches"
    __table_args__ = (
        UniqueConstraint(
            "plan_id", "blueprint_type_id", "sequence", name="uq_plan_invention_batch"
        ),
        Index("ix_build_plan_invention_batches_plan", "plan_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[int] = mapped_column(
        ForeignKey("build_plans.id", ondelete="CASCADE"), nullable=False
    )
    # The INVENTED blueprint type — the invention_json overlay's key.
    blueprint_type_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sequence: Mapped[int] = mapped_column(nullable=False)
    attempts: Mapped[int] = mapped_column(nullable=False)
    # BPC runs one success of this batch banks (the overlay's value, or
    # the escalated decryptor's for an escalated re-arm).
    runs_per_success: Mapped[int] = mapped_column(nullable=False)
    # The successes the proposal was sized to cover — the batch
    # confidence display's target.
    successes_target: Mapped[int] = mapped_column(nullable=False)
    # An escalation override (decryptor name); NULL = the plan's pin.
    decryptor: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # The arm-time cause scaffold; NULL for the export purchase and
    # owner-installed batches.
    cause: Mapped[str | None] = mapped_column(Text, nullable=True)
    # "pending" | "installed" | "settled" | "cancelled"
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    attempts_installed: Mapped[int | None] = mapped_column(nullable=True)
    successes: Mapped[int | None] = mapped_column(nullable=True)
    job_keys_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The batch's boundary — jobs starting at or after it belong here.
    armed_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)


class BuildPlanInventionState(Base, TimestampMixin):
    """The invention retry loop's owner state for one invented blueprint
    of a plan (M9's lifecycle variant, slice 2). NULL `halted` = the
    loop runs; "cancelled" = a declined re-arm (resumable — the
    quick ✕ on the wave card); "descoped" / "bought" = decisions of
    record from the budget-exhaustion prompt (terminal for the loop;
    the remaining need and stranded materials stay plan-visible).
    Budget EXTENSION needs no column: the armed row beyond the ceiling
    is itself the record."""

    __tablename__ = "build_plan_invention_state"
    __table_args__ = (
        UniqueConstraint("plan_id", "blueprint_type_id", name="uq_plan_invention_state"),
        Index("ix_build_plan_invention_state_plan", "plan_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[int] = mapped_column(
        ForeignKey("build_plans.id", ondelete="CASCADE"), nullable=False
    )
    blueprint_type_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    halted: Mapped[str | None] = mapped_column(String(16), nullable=True)
    halted_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)


class LpOffer(Base, TimestampMixin):
    """One loyalty-store offer from ESI's public loyalty route
    (#358's first-party pair: the store list from the SDE mirror, the
    offers per store; fuzzwork's lpstore CSVs retired with it). Keyed
    by the game's own pair — offer_id × store corporation — because
    the ids are per-store OFFER-TEMPLATE ids shared across stores
    (live-audited: 3,333 distinct ids across 32,009 offers, one id in
    173 stores; unique within each store; the retired dataset hid
    this with a synthetic row counter). `quantity` is BPCs (or units)
    per offer — runs per LP BPC stay pinned at 1 in the consuming
    surfaces (neither source carries run counts). Snapshot-replaced
    wholesale on every sync."""

    __tablename__ = "lp_offers"
    __table_args__ = (Index("ix_lp_offers_type", "type_id"),)

    offer_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    corporation_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # The offered item (a blueprint type for the BPC offers the
    # planner consumes).
    type_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    quantity: Mapped[int] = mapped_column(nullable=False)
    lp_cost: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # ESI's third cost column, verbatim — nonzero on some rows,
    # semantics unrecorded (interpretation is query-layer).
    ak_cost: Mapped[int] = mapped_column(BigInteger, nullable=False)
    isk_cost: Mapped[int] = mapped_column(BigInteger, nullable=False)


class LpOfferRequirement(Base, TimestampMixin):
    """One loyalty-store offer's item requirement, flattened from the
    ESI offer's inline required_items (the CSV pair's requirements
    table shape, reached without the second file). Keyed by the store
    pair plus the item — the offer join must carry the corporation,
    never the shared offer id alone. No FK to lp_offers — both are one
    snapshot's mirror, replaced together."""

    __tablename__ = "lp_offer_requirements"

    corporation_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    offer_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    type_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    quantity: Mapped[int] = mapped_column(nullable=False)


class AssetName(Base, TimestampMixin):
    """A custom item name from ESI's assets/names endpoint (M6's
    container bucketing): the in-game label on a station container or
    other renamed item. Written by a best-effort pass after the asset
    snapshot replace and persisted independently of the wholesale-
    replaced assets, so a failed name fetch keeps the previous names
    (a batch containing any never-named id fails wholesale with 404 —
    the sync falls back to per-item requests)."""

    __tablename__ = "asset_names"

    owner_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    item_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)


class CharacterLoyalty(Base, TimestampMixin):
    """One character's loyalty-point balance with one corporation,
    synced from ESI's loyalty endpoint and replaced wholesale per
    character (M6's LP acquisition node — currency balances; the offer
    variants are a curated pin until M15 syncs the lpstore dataset)."""

    __tablename__ = "character_loyalty"

    character_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    corporation_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    points: Mapped[int] = mapped_column(nullable=False)


class CapabilitySnapshot(Base, TimestampMixin):
    """One completed catalog-scale capability pass for one pool (M12):
    the ranked Capability page's cached result, refreshed on demand —
    never incrementally updated. The match rows hang off it and are
    replaced wholesale together with it. `pool_key` is the canonical
    pool composition (the main's corporation plus the sorted
    participant character ids) PLUS the margin pricing identity (the
    hub row id and the cost-basis slug — the M12 margin slice's
    compute-site decision: market and basis are view state that
    selects the key, so each combination keeps its own snapshot and
    margins always ride the match they were priced with)."""

    __tablename__ = "capability_snapshots"

    id: Mapped[int] = mapped_column(primary_key=True)
    pool_key: Mapped[str] = mapped_column(String(200), unique=True)
    corporation_id: Mapped[int | None] = mapped_column(BigInteger)
    # The resolved participant ids at compute time (JSON list) — the
    # pool picker re-renders what was matched.
    participants_json: Mapped[str] = mapped_column(Text, nullable=False)
    product_count: Mapped[int] = mapped_column(nullable=False)
    # {"producible": n, "partial": n, "blocked": n} — the footer's
    # counts, read without walking the rows.
    class_counts_json: Mapped[str] = mapped_column(Text, nullable=False)
    # The margins' pricing identity: the hub row the book was read at
    # (None = no market chosen — margins all None, the match stands)
    # and the cost basis as JSON ({"mode": ...} — what the margins were
    # computed at, for the page's freshness story). `buy_market_id`
    # records the split buy side (issue #189; None = buy followed the
    # sell hub — single-market pricing).
    market_id: Mapped[int | None] = mapped_column()
    buy_market_id: Mapped[int | None] = mapped_column()
    basis_json: Mapped[str] = mapped_column(Text, nullable=True)


class CapabilityMatchRow(Base, TimestampMixin):
    """One target's match result inside a snapshot: the buildability
    class, the per-type gap counts (the ranked table's fields), and
    the typed gap lists as JSON — the per-target gap report's input,
    so the report slice never re-walks the chain. `target_name` and
    `group_name` are materialized at compute time (the snapshot is an
    as-of view; an SDE release's renames land at the next refresh)."""

    __tablename__ = "capability_matches"
    __table_args__ = (
        Index(
            "ix_capability_matches_sort",
            "snapshot_id",
            "buildability",
            "total_gaps",
            "target_name",
        ),
    )

    snapshot_id: Mapped[int] = mapped_column(
        ForeignKey("capability_snapshots.id", ondelete="CASCADE"),
        primary_key=True,
    )
    target_type_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    target_name: Mapped[str] = mapped_column(String(200), nullable=False)
    group_name: Mapped[str | None] = mapped_column(String(100))
    buildability: Mapped[str] = mapped_column(String(16), nullable=False)
    # True when any chain node builds from an invention-sourced
    # blueprint (the settled in-pool path) — a producible row may hold
    # no blueprint at all, and the ranked table says so.
    via_invention: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    skill_gaps: Mapped[int] = mapped_column(nullable=False)
    blueprint_gaps: Mapped[int] = mapped_column(nullable=False)
    lp_gaps: Mapped[int] = mapped_column(nullable=False)
    facility_gaps: Mapped[int] = mapped_column(nullable=False)
    total_gaps: Mapped[int] = mapped_column(nullable=False)
    gap_json: Mapped[str] = mapped_column(Text, nullable=False)
    # The margin slice (M12): the percent return on one run of the
    # target's blueprint at the snapshot's market + basis — None with
    # `margin_unpriced` counting the unpriceable components whenever a
    # side degrades (the install-cost convention; never a guessed
    # number). `margin_output` is the run's output count (the target's
    # products per run — materialized like target_name, an as-of value).
    # `margin_stub` marks a sell-side-only margin: the mirror
    # publishes no real bill for the target's blueprint (an empty or
    # ≤2-unit placeholder list — CCP's 1× Tritanium stub on
    # special-edition/event hulls), so the run prices the sell side
    # alone; rendered distinctly, never as a buildable return.
    margin_percent: Mapped[float | None] = mapped_column(nullable=True)
    margin_unpriced: Mapped[int] = mapped_column(nullable=False, default=0)
    margin_output: Mapped[int | None] = mapped_column(nullable=True)
    margin_stub: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class WalletBalance(Base, TimestampMixin):
    """One division's wallet balance, verbatim from
    /corporations/{id}/wallets/ (M16's wallet sync). Snapshot-replaced
    per owner per sync — the current balances, never history (the
    journal's running-balance column is the historical view)."""

    __tablename__ = "wallet_balances"

    owner_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    division: Mapped[int] = mapped_column(primary_key=True)
    balance: Mapped[float] = mapped_column(Float, nullable=False)


class WalletJournal(Base, TimestampMixin):
    """One wallet journal entry, verbatim from
    /corporations/{id}/wallets/{division}/journal/. Append-only: rows
    insert-if-absent on (owner, division, entry id) and are never
    rewritten or pruned by sync — this table IS M16's realized-cost
    record. `context_id` carries the industry Job ID on fee entries
    (the automatic job association's join key); `reason` is the
    player-provided comment (the tag-suggestion prefill). Division sits
    in the primary key so overlapping entry ids across divisions can
    never collide. A future admin prune of baselined, unassociated
    entries older than N years is the growth escape valve."""

    __tablename__ = "wallet_journal"
    __table_args__ = (
        Index("ix_wallet_journal_owner_date", "owner_type", "owner_id", "date"),
        Index("ix_wallet_journal_context", "owner_type", "owner_id", "context_id"),
        Index(
            "ix_wallet_journal_division",
            "owner_type",
            "owner_id",
            "division",
            "date",
        ),
    )

    owner_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    division: Mapped[int] = mapped_column(primary_key=True)
    entry_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    date: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
    # ESI has used both spellings across versions; the sync stores
    # whichever the row carries.
    ref_type: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Signed: expenses negative, revenue positive.
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    balance: Mapped[float] = mapped_column(Float, nullable=False)
    context_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    first_party_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    second_party_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class WalletJournalSync(Base, TimestampMixin):
    """One division's journal-sync marker (the incremental walk's
    state): `backfill_complete` flips when the first sync has walked to
    the retention cutoff (or ESI's end), `backfill_page` is the deepest
    page a size-capped backfill reached so the next pass resumes deeper
    instead of re-walking, and `synced_at` advances every pass. Sync
    machinery like sync_runs, not consumer data."""

    __tablename__ = "wallet_journal_syncs"

    owner_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    division: Mapped[int] = mapped_column(primary_key=True)
    backfill_complete: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    backfill_page: Mapped[int] = mapped_column(nullable=False, default=0)
    synced_at: Mapped[datetime] = mapped_column(
        DateTime(), nullable=False, default=utc_now
    )


class WalletTransaction(Base, TimestampMixin):
    """One wallet transaction, verbatim from
    /corporations/{id}/wallets/{division}/transactions/ — the market
    record the journal lacks (owner direction 2026-12-14: the journal's
    market entries carry no item or count, so linking entries to plans
    needs this join). Append-only on the game-global transaction id;
    `journal_ref_id` is the exact join back to the wallet_journal entry
    carrying the same transfer — #318's recommended-tag matching rides
    the same join. `location_id` is where the trade executed (the
    break-even readout's observed rates read it, owner direction
    2026-12-23) — NULL on history predating the column, and the
    observation degrades honestly. Division sits in the primary key
    with the walk's per-division shape (the journal's pattern), though
    transaction ids are game-global."""

    __tablename__ = "wallet_transactions"
    __table_args__ = (
        Index(
            "ix_wallet_transactions_journal",
            "owner_type",
            "owner_id",
            "journal_ref_id",
        ),
    )

    owner_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    division: Mapped[int] = mapped_column(primary_key=True)
    transaction_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    journal_ref_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    type_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    is_buy: Mapped[bool] = mapped_column(Boolean, nullable=False)
    quantity: Mapped[int] = mapped_column(nullable=False)
    unit_price: Mapped[float] = mapped_column(Float, nullable=False)
    client_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    date: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
    location_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class WalletDivision(Base, TimestampMixin):
    """One division's owner-facing config (M16): the corp-renamed name
    (from esi-corporations.read_divisions.v1 when the grant holds it;
    NULL renders the fallback label — division 1 is Master by game
    rule), the reconciliation opt-in (`reconcile` — association with
    jobs/plans is never required; off means the wallet surfaces stay a
    pure read-only browser), and the baseline cutoff (`baseline_at` —
    entries dated at or before it are excluded from unreconciled
    counts and tagging offers, the bulk dismissal of history)."""

    __tablename__ = "wallet_divisions"

    owner_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    division: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    reconcile: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    baseline_at: Mapped[datetime | None] = mapped_column(
        DateTime(), nullable=True
    )


class HangarDivision(Base, TimestampMixin):
    """One corp hangar division's renamed name (issue #225): from
    esi-corporations.read_divisions.v1 when the grant holds it; NULL
    renders the fallback label — division 1 is Master by game rule. The
    names feed the location-path vocabulary (structure · division ·
    container) the plan surfaces read."""

    __tablename__ = "hangar_divisions"

    owner_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    division: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str | None] = mapped_column(String(200), nullable=True)


class WalletEntryTag(Base, TimestampMixin):
    """One journal entry's review state (M16 slice 3): `tagged`
    associates it to a plan — optionally a node within it — as an
    expense or revenue of the realized ledger; `dismissed` marks it
    not-for-reconciliation. One row max per entry (the unique
    constraint is the one-entry-one-plan rule, v1); both states are
    reversible by deleting the row. Keyed on the entry's identity,
    never on build_plan_jobs rows (wholesale-rewritten every refresh).
    `kind` is written from the amount's sign at save; `note` carries
    the player's reason comment where the tag form prefilled one."""

    __tablename__ = "wallet_entry_tags"
    __table_args__ = (
        UniqueConstraint(
            "owner_type",
            "owner_id",
            "division",
            "entry_id",
            name="uq_wallet_entry_tag",
        ),
        Index("ix_wallet_entry_tags_plan", "plan_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_type: Mapped[str] = mapped_column(String(16), nullable=False)
    owner_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    division: Mapped[int] = mapped_column(nullable=False)
    entry_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # "tagged" | "dismissed"
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    # Required when tagged; NULL when dismissed.
    plan_id: Mapped[int | None] = mapped_column(
        ForeignKey("build_plans.id", ondelete="CASCADE"), nullable=True
    )
    # Optional node-level attribution within the tagged plan.
    node_id: Mapped[int | None] = mapped_column(
        ForeignKey("build_plan_nodes.id", ondelete="CASCADE"), nullable=True
    )
    # "expense" | "revenue", from the amount's sign at save.
    kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class CorpLoyalty(Base, TimestampMixin):
    """One corporation's curated LP balance (M16 slice 4): corp LP has
    no ESI route (esi/esi-issues#1350), so the balance is a user-state
    entry — one row per LP-issuing corporation, overwritten on each
    entry. If #1350 resolves, a sync kind upserts this table and the
    entry form retires."""

    __tablename__ = "corp_loyalty"

    # The LP-issuing NPC corporation (the loyalty balances' key — the
    # same key the offer catalog joins on).
    corporation_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    balance: Mapped[int] = mapped_column(nullable=False)
    # When/where the balance was last verified.
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class CorpLoyaltyDistribution(Base, TimestampMixin):
    """One corp-LP withdrawal to a character (M16 slice 4): the
    in-game distribution step is gameplay — this is the record. The
    balance decrements in the same transaction as the trail row."""

    __tablename__ = "corp_loyalty_distributions"
    __table_args__ = (
        Index(
            "ix_corp_loyalty_distributions_corp",
            "corporation_id",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # No FK — the issuer is an NPC corporation the universe cache
    # names, not an app entity (the mirror-philosophy column).
    corporation_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    character_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    points: Mapped[int] = mapped_column(nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    distributed_at: Mapped[datetime] = mapped_column(
        DateTime(), nullable=False, default=utc_now
    )


class WebhookEndpoint(Base, TimestampMixin):
    """One outbound webhook destination (M16 slice 5): the plan
    notifications' channel-agnostic payloads POSTed as JSON. The
    secret signs the body (X-Signature: hex HMAC-SHA256) when set;
    `event_kinds` is a space-separated notification-kind filter
    (empty = all); disabled endpoints sweep nothing."""

    __tablename__ = "webhook_endpoints"

    id: Mapped[int] = mapped_column(primary_key=True)
    # https enforced at save (the route's validation).
    url: Mapped[str] = mapped_column(Text, nullable=False)
    secret: Mapped[str | None] = mapped_column(Text, nullable=True)
    event_kinds: Mapped[str] = mapped_column(Text, nullable=False, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class WebhookDelivery(Base, TimestampMixin):
    """One endpoint × notification delivery attempt log (M16 slice 5):
    the unique constraint is the idempotence and retry-resume key — a
    failed delivery resumes next tick (attempts counts the tries), a
    delivered one never re-sends. Delivered is not read: the in-app
    read_at stays the in-app concern. `notification_id` SET-NULLs on
    notification cleanup; the denormalized plan_id/kind keep the log
    legible after."""

    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        UniqueConstraint(
            "endpoint_id", "notification_id", name="uq_webhook_delivery"
        ),
        Index("ix_webhook_deliveries_endpoint", "endpoint_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    endpoint_id: Mapped[int] = mapped_column(
        ForeignKey("webhook_endpoints.id", ondelete="CASCADE"), nullable=False
    )
    notification_id: Mapped[int | None] = mapped_column(
        ForeignKey("build_plan_notifications.id", ondelete="SET NULL"),
        nullable=True,
    )
    plan_id: Mapped[int] = mapped_column(nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    # "ok" | "error"
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    response_status: Mapped[int | None] = mapped_column(nullable=True)
    attempts: Mapped[int] = mapped_column(nullable=False, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(
        DateTime(), nullable=True
    )


class HaulingPickup(Base, TimestampMixin):
    """One type's picked-up count against the Hauling pickup bill
    (issue #540, the double-buy bridge): the shopping state between
    buying an item and the sync measuring its arrival. Keyed by type
    alone — the bill stacks every plan's gap into one line per type,
    so the marking rides the same unit; single-corp by construction.
    The remaining-to-buy reads gap − picked, clamped at zero, and the
    row prunes when the type leaves the bill (the gap resolved or the
    plans moved on) — the marking is the bridge, never the record:
    the wallet's purchase tracking owns purchase history."""

    __tablename__ = "hauling_pickups"

    type_id: Mapped[int] = mapped_column(primary_key=True)
    picked_qty: Mapped[int] = mapped_column(nullable=False)
