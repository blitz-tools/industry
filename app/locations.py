"""Location-path resolution: the full-depth place strings (structure ·
division · container chain) every plan surface reads — the blueprint
roster's Location column, the materials stock lines, the wave setup
sheets, and the source selector all render through this one resolver
so where-from reads identically everywhere (the plan-display design
session, 2026-12-08).

A location id may be a station/structure — or the item id of the
office/container it sits in. The owner's asset snapshot provides the
hops: each `assets.item_id = location_id` row is one hop outward, its
own `location_id` naming the next level; the walk ends at an id that
is no asset row (the station/structure, resolved through
`universe_locations`). The division segment comes from the
hangar-level row's `location_flag` (`CorpSAG1..7`), named through the
synced `hangar_divisions` when the corp's grant holds the divisions
scope (issue #225). Unknown ids degrade to `#<id>` — never an error.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .esi.assets import OFFICE_FLAGS, OWNER_CORPORATION
from .industry import CORP_DIVISION_FLAGS, type_names
from .models import Asset, AssetName, HangarDivision, UniverseLocation

# Container chains deeper than this read as malformed data, not walked.
MAX_CHAIN_DEPTH = 4


async def hangar_division_names(
    db: AsyncSession, corporation_id: int | None
) -> dict[int, str]:
    """The corporation's synced hangar division names (issue #225):
    division number → name, only divisions carrying a persisted name
    (the divisions scope's sync; absent names render the bare
    `Div n` label)."""
    if corporation_id is None:
        return {}
    rows = (
        await db.execute(
            select(HangarDivision.division, HangarDivision.name).where(
                HangarDivision.owner_type == OWNER_CORPORATION,
                HangarDivision.owner_id == corporation_id,
                HangarDivision.name.is_not(None),
            )
        )
    ).all()
    return {division: name for division, name in rows}


@dataclass(frozen=True)
class LocationSpec:
    """One render target: the thing whose place string is wanted.
    `key` is the caller's handle (a source ref, an item id as str);
    `location_flag` is the row's own flag — the division when the thing
    sits loose in a corp hangar rather than inside a container."""

    key: str
    location_id: int
    location_flag: str | None
    owner_type: str
    owner_id: int


async def location_paths(
    db: AsyncSession, specs: Sequence[LocationSpec]
) -> dict[str, str]:
    """Full-depth place strings for the specs, keyed by each spec's
    `key`: `Structure · Div n (name) · Container`, outermost segment
    first. One batched walk fills the hop map for every spec, then one
    read per name source — universe locations, container custom names,
    container type names, hangar division names."""
    if not specs:
        return {}

    # The hop map: (owner_type, owner_id, item_id) -> the container
    # row's (location_id, location_flag, type_id). Filled breadth-first
    # so every spec's chain shares the reads; cycles break on `seen`.
    hops: dict[tuple[str, int, int], tuple[int, str | None, int]] = {}
    seen: set[tuple[str, int, int]] = set()
    frontier = {(s.owner_type, s.owner_id, s.location_id) for s in specs}
    for _ in range(MAX_CHAIN_DEPTH):
        probe = frontier - seen
        if not probe:
            break
        seen |= probe
        by_owner: dict[tuple[str, int], set[int]] = {}
        for owner_type, owner_id, item_id in probe:
            by_owner.setdefault((owner_type, owner_id), set()).add(item_id)
        next_frontier: set[tuple[str, int, int]] = set()
        for (owner_type, owner_id), item_ids in by_owner.items():
            rows = (
                await db.execute(
                    select(
                        Asset.item_id,
                        Asset.location_id,
                        Asset.location_flag,
                        Asset.type_id,
                    ).where(
                        Asset.owner_type == owner_type,
                        Asset.owner_id == owner_id,
                        Asset.item_id.in_(item_ids),
                    )
                )
            ).all()
            for item_id, parent_id, flag, type_id in rows:
                hops[(owner_type, owner_id, item_id)] = (parent_id, flag, type_id)
                next_frontier.add((owner_type, owner_id, parent_id))
        frontier = next_frontier

    # Per-spec walk over the shared map: the container chain
    # (innermost first) and the hangar-level flag — the outermost
    # container's own flag when the chain is non-empty, the spec's own
    # flag when the thing sits loose in the hangar. The office MARKER
    # (an Office/OfficeFolder-flagged asset row at the office container
    # id, the live Upwell shape) is structural, not a container: the
    # walk ends at its parent (the structure) without a segment, and
    # the division stays the previous row's flag.
    chains: dict[str, list[int]] = {}
    hangar_flags: dict[str, str | None] = {}
    terminals: dict[str, int] = {}
    for spec in specs:
        current = (spec.owner_type, spec.owner_id, spec.location_id)
        chain: list[int] = []
        flag = spec.location_flag
        for _ in range(MAX_CHAIN_DEPTH):
            hop = hops.get(current)
            if hop is None:
                break
            parent_id, hop_flag, _type_id = hop
            if hop_flag in OFFICE_FLAGS:
                current = (spec.owner_type, spec.owner_id, parent_id)
                break
            chain.append(current[2])
            flag = hop_flag
            current = (spec.owner_type, spec.owner_id, parent_id)
        chains[spec.key] = chain
        hangar_flags[spec.key] = flag
        terminals[spec.key] = current[2]

    # Name sources, one batched read each.
    structure_names: dict[int, str] = {}
    terminal_ids = set(terminals.values())
    if terminal_ids:
        structure_names = dict(
            (
                await db.execute(
                    select(UniverseLocation.location_id, UniverseLocation.name).where(
                        UniverseLocation.location_id.in_(terminal_ids)
                    )
                )
            ).all()
        )
    container_ids = {item_id for chain in chains.values() for item_id in chain}
    custom_names: dict[int, str] = {}
    if container_ids:
        custom_names = dict(
            (
                await db.execute(
                    select(AssetName.item_id, AssetName.name).where(
                        AssetName.item_id.in_(container_ids)
                    )
                )
            ).all()
        )
    container_type_ids = {
        hop[2] for hop in hops.values() if hop[2] is not None
    }
    type_name_map = await type_names(db, list(container_type_ids))
    division_names: dict[int, str | None] = {}
    corp_ids = {s.owner_id for s in specs if s.owner_type == OWNER_CORPORATION}
    for corp_id in corp_ids:
        for division, name in (
            await db.execute(
                select(HangarDivision.division, HangarDivision.name).where(
                    HangarDivision.owner_type == OWNER_CORPORATION,
                    HangarDivision.owner_id == corp_id,
                )
            )
        ).all():
            division_names[division] = name

    def container_name(item_id: int, type_id: int | None) -> str:
        custom = custom_names.get(item_id)
        if custom:
            return custom
        if type_id is not None:
            return type_name_map.get(type_id, f"#{item_id}")
        return f"#{item_id}"

    paths: dict[str, str] = {}
    for spec in specs:
        segments = [structure_names.get(terminals[spec.key])
                    or f"#{terminals[spec.key]}"]
        division = CORP_DIVISION_FLAGS.get(hangar_flags[spec.key] or "")
        if division is not None:
            segment = f"Div {division}"
            if spec.owner_type == OWNER_CORPORATION:
                name = division_names.get(division)
                if name:
                    segment = f"Div {division} ({name})"
            segments.append(segment)
        chain = chains[spec.key]
        for item_id in reversed(chain):  # outermost container first
            hop = hops.get((spec.owner_type, spec.owner_id, item_id))
            segments.append(container_name(item_id, hop[2] if hop else None))
        paths[spec.key] = " · ".join(segments)
    return paths
