"""The compressed-ore catalog reader (#188 M1) against the fixture
world — every shape live-probed 2026-12-09: classification (compressed
ore rides the base ore's group under the Asteroid category; legacy
`Batch Compressed` ore keeps mineral yields but drops by prefix; the
unpublished ice-compression blueprint drops by category), the yields'
per-portion basis (the #188 golden values, matching the prior-art
constants credited in THIRD_PARTY_NOTICES.md), ice's self-exclusion
through the mineral filter alone, the moon ore staying a candidate with
its non-mineral row filtered out, and the attribute-790 ore-to-skill
mapping (both valueInt and valueFloat sides)."""

import pytest

from app.industry import MINERAL_IDS, compressed_ore_catalog
from tests.sde_mirror import seed_blueprint_mirror

# The catalog's expectation over the standard fixture world: every
# published Asteroid `Compressed %` type with at least one MINERAL_IDS
# row — grades and moon ore in, raw/legacy/ice/blueprint out.
EXPECTED_TYPE_IDS = {62516, 62517, 62572, 62586, 62457}


@pytest.fixture
async def catalog(db_session):
    await seed_blueprint_mirror(db_session)
    return {ore.type_id: ore for ore in await compressed_ore_catalog(db_session)}


async def test_catalog_membership_pins_the_classification_rules(catalog):
    """Exactly the five expected types appear over the standard world."""
    assert set(catalog) == EXPECTED_TYPE_IDS


async def test_catalog_orders_by_name(catalog, db_session):
    ores = await compressed_ore_catalog(db_session)
    assert [ore.name for ore in ores] == sorted(ore.name for ore in ores)


async def test_veldspar_yields_match_the_golden(catalog):
    """One portion = 100 units, and `quantity` is the base amount per
    portion — the #188 golden: compressed Veldspar, 400 Tritanium."""
    veldspar = catalog[62516]
    assert veldspar.name == "Compressed Veldspar"
    assert veldspar.yields == {34: 400}


async def test_grade_variants_carry_their_own_yields(catalog):
    """The II-Grade variant reads its own richer row (live 420), not
    the base ore's."""
    assert catalog[62517].yields == {34: 420}


async def test_spodumain_and_mercoxit_match_the_goldens(catalog):
    """The multi-mineral goldens, verbatim from the issue record."""
    assert catalog[62572].yields == {
        34: 48000, 37: 1000, 38: 160, 39: 80, 40: 40,
    }
    assert catalog[62586].yields == {11399: 140}


async def test_ice_self_excludes_through_the_mineral_filter(catalog):
    """Compressed Blue Ice is a published Asteroid ore whose yields are
    fuel and isotopes — no mineral rows, no catalog entry. Nothing
    else excludes it: category, prefix, and published all pass."""
    assert 28433 not in catalog


async def test_moon_ore_stays_a_candidate(catalog):
    """Compressed Coesite carries real mineral rows (Pyerite, Mexallon)
    beside its moon output — a legitimate mineral source. The
    Silicates row (16636) is filtered out by MINERAL_IDS."""
    coesite = catalog[62457]
    assert coesite.group_name == "Ubiquitous Moon Asteroids"
    assert coesite.yields == {35: 2000, 36: 400}


async def test_prefix_and_category_edges_are_out(catalog):
    """Raw ore (Veldspar) and the legacy Batch Compressed family (real
    mineral yields, wrong prefix) stay out; the unpublished
    ice-compression blueprint — which matches the pattern from the
    Blueprint category — stays out with them."""
    assert 1230 not in catalog
    assert 28367 not in catalog
    assert 28494 not in catalog


async def test_ore_skill_mapped_via_dogma_790(catalog):
    """Every entry names its ore-family Processing skill through
    attribute 790 — live rows ride valueFloat (Veldspar 60377, the
    Complex 60380, Mercoxit 12189, the moon family 46152); the
    II-Grade row pins the valueInt side of the coalesce."""
    assert catalog[62516].skill_id == 60377
    assert catalog[62517].skill_id == 60377
    assert catalog[62572].skill_id == 60380
    assert catalog[62586].skill_id == 12189
    assert catalog[62457].skill_id == 46152


async def test_ore_fields_mirror_the_type_row(db_session):
    """Group (the BASE ore's — never a 'Compressed X' group) and volume
    read straight from invTypes."""
    await seed_blueprint_mirror(db_session)
    ores = {ore.type_id: ore for ore in await compressed_ore_catalog(db_session)}
    veldspar = ores[62516]
    assert veldspar.group_name == "Veldspar"
    assert veldspar.volume == pytest.approx(0.001)
    assert veldspar.type_id == 62516


async def test_mineral_ids_covers_the_eight_minerals():
    """The target set is exactly the eight — Tritanium through Megacyte
    plus Morphite; ice products absent."""
    assert MINERAL_IDS == (34, 35, 36, 37, 38, 39, 40, 11399)
