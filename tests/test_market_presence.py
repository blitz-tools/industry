"""The plan's market presence (#365): the Market tab's listings +
burn-down block — the sold half (wallet transactions, the ground
truth), the listed half (the corp-orders sync kind), and the realized
sell rate that feeds #190's target-quantity recommendations and #362's
dashboard columns.

The owner's worked example is the validation shape: 20 sold in 5 hours
→ 4/hour → a 3-day target is 24 × 3 × 4 = 288.
"""

import json
from datetime import timedelta

import pytest
import respx

from app.db import utc_now
from app.markets import HubRow
from app.models import (
    BuildPlan,
    BuildPlanMarketReading,
    CorpMarketOrder,
    MarketHistory,
    MarketOrder,
    SyncHub,
    UniverseLocation,
    WalletEntryTag,
    WalletJournal,
    WalletTransaction,
)
from app.presence import (
    break_even_composition,
    campaign_window_ends,
    expected_returns_view,
    market_presence_view,
    markets_to_target_types,
    plan_sold_counts,
    sales_projection,
    sell_rate,
    sell_through_view,
)
from tests.test_planner_chain import (  # noqa: F401  (fixtures)
    CARBIDE,
    TYPHOON,
    chain_db,
)
from tests.test_planner_plan import planner_db  # noqa: F401  (fixture)
from tests.test_plans_correlation import CORP, _export
from tests.test_wallet_tagging import (  # noqa: F401
    _login_director,
    _mock_director,
)

STATION = 60005686

# Transaction ids unique across the file.
_tx_seq = iter(range(700_000, 800_000))


def _sale(
    type_id: int,
    quantity: int,
    unit_price: float,
    date,
    *,
    is_buy: bool = False,
    division: int = 1,
) -> WalletTransaction:
    return WalletTransaction(
        owner_type="corporation",
        owner_id=CORP,
        division=division,
        transaction_id=next(_tx_seq),
        journal_ref_id=None,
        type_id=type_id,
        is_buy=is_buy,
        quantity=quantity,
        unit_price=unit_price,
        client_id=9000001,
        date=date,
    )


def _listing(
    order_id: int,
    *,
    type_id: int = TYPHOON,
    volume_remain: int = 24,
    volume_total: int = 25,
    price: float = 73_900_000.0,
    location_id: int = STATION,
    issued=None,
    duration: int = 90,
    is_buy_order: bool = False,
) -> CorpMarketOrder:
    return CorpMarketOrder(
        owner_type="corporation",
        owner_id=CORP,
        order_id=order_id,
        region_id=10000002,
        type_id=type_id,
        location_id=location_id,
        is_buy_order=is_buy_order,
        price=price,
        volume_remain=volume_remain,
        volume_total=volume_total,
        min_volume=None if is_buy_order else 1,
        escrow=None,
        range="station",
        issued=issued or utc_now() - timedelta(days=2),
        duration=duration,
        issued_by=1234,
        wallet_division=1,
    )


async def _aged_plan(db, units: int = 20) -> BuildPlan:
    """An exported plan whose campaign started three days back — the
    burn-down's `since` bound reads its export date."""
    plan = await _export(db, units=units)
    plan.created_at = utc_now() - timedelta(days=3)
    await db.commit()
    return plan


# Journal entry ids unique across the file.
_entry_seq = iter(range(910_000, 920_000))


def _tagged_sale(
    type_id: int,
    quantity: int,
    unit_price: float,
    date,
    plan_id: int,
) -> list:
    """A sale with its journal entry and a tagged revenue claim — the
    ledger association the tag-first rule reads (_sale_counts_for_plan):
    the entry's id is the transaction's journal_ref_id, so the
    ownership map's primary join claims it."""
    tx = _sale(type_id, quantity, unit_price, date)
    tx.journal_ref_id = next(_entry_seq)
    entry = WalletJournal(
        owner_type="corporation",
        owner_id=CORP,
        division=1,
        entry_id=tx.journal_ref_id,
        date=date,
        ref_type="market_transaction",
        description="Market sale",
        reason=None,
        amount=quantity * unit_price,
        balance=0.0,
        context_id=tx.transaction_id,
        first_party_id=CORP,
        second_party_id=tx.client_id,
    )
    tag = WalletEntryTag(
        owner_type="corporation",
        owner_id=CORP,
        division=1,
        entry_id=entry.entry_id,
        state="tagged",
        plan_id=plan_id,
        node_id=None,
        kind="revenue",
        note=None,
    )
    return [tx, entry, tag]


async def test_sell_rate_reads_the_sold_half(chain_db):  # noqa: F811
    """The owner's worked example: 20 sold across a 5-hour span reads
    4/hour (and 96/day for the target math)."""
    await _aged_plan(chain_db)
    now = utc_now()
    chain_db.add_all(
        [
            _sale(TYPHOON, 8, 73_900_000.0, now - timedelta(hours=24)),
            _sale(TYPHOON, 7, 73_900_000.0, now - timedelta(hours=22)),
            _sale(TYPHOON, 5, 73_100_000.0, now - timedelta(hours=19)),
        ]
    )
    await chain_db.commit()

    rate = await sell_rate(chain_db, CORP, TYPHOON)

    assert rate is not None
    assert rate.sold == 20
    assert rate.proceeds == 8 * 73_900_000.0 + 7 * 73_900_000.0 + 5 * 73_100_000.0
    assert rate.span_hours == 5.0
    assert rate.per_hour == 4.0
    assert rate.per_day == 96.0
    assert len(rate.sales) == 3


async def test_campaign_window_closes_at_the_next_campaign(chain_db):  # noqa: F811
    """The plan-owned count (the 2026-12-17 fix): a plan's sold count
    stops where the next campaign of the same type starts — the
    successor's export, once it went on to sell (a draft or active
    export closes nothing — that plan hasn't sold), or the plan's own
    sold-out, whichever comes first. Two campaigns of one type read
    their OWN sales; the count is never the type's additive total
    across plans."""
    now = utc_now()
    first = await _aged_plan(chain_db, units=20)
    first.status = "sales"
    first.completed_at = first.created_at + timedelta(hours=6)
    # The sold-out lagged past the successor's export — the successor's
    # export still wins as the window's close.
    first.finished_at = now - timedelta(hours=3)
    await chain_db.commit()

    # A draft export in between — never a campaign, closes nothing:
    # the first campaign's sales keep counting past it.
    draft = await _export(chain_db, units=5)
    draft.created_at = first.created_at + timedelta(hours=12)
    await chain_db.commit()

    # The successor campaign: same corporation and type, exported after
    # the draft, already selling.
    successor = await _export(chain_db, units=50)
    successor.created_at = first.created_at + timedelta(days=2)
    successor.status = "sales"
    successor.completed_at = successor.created_at + timedelta(hours=6)
    await chain_db.commit()

    chain_db.add_all(
        [
            # The first campaign's twenty — inside its own window.
            _sale(TYPHOON, 20, 73_900_000.0, first.created_at + timedelta(days=1)),
            # The successor's fifty — inside its own.
            _sale(
                TYPHOON, 50, 74_100_000.0, successor.created_at + timedelta(hours=12)
            ),
        ]
    )
    await chain_db.commit()

    ends = await campaign_window_ends(chain_db, [first, successor])
    assert ends[first.id] == successor.created_at
    assert ends[successor.id] is None  # The last campaign: open while selling.

    counts = await plan_sold_counts(chain_db, [first, successor])
    assert counts[first.id] == 20  # never the additive 70
    assert counts[successor.id] == 50

    # The detail burn-down reads the same window: the first campaign's
    # own sold count and proceeds, never the successor's sales in it.
    view = await market_presence_view(chain_db, first)
    assert view["sold"] == 20
    assert view["proceeds"] == 20 * 73_900_000.0


async def test_tagged_sales_belong_to_their_plan(chain_db):  # noqa: F811
    """The tag-first attribution (owner direction 2026-12-22, the live
    plan-7 case): a successor drafted while the predecessor still
    sells opens an overlapping window — the type-only heuristic cannot
    split whose stock sold, but the ledger's revenue tags can. A
    tagged sale counts for its tagged plan alone; the untagged
    residue keeps the heuristic (and genuinely-shared sales stay
    shared until tagged). Both surfaces read the same rule."""
    first = await _aged_plan(chain_db, units=20)
    first.status = "sales"
    first.completed_at = first.created_at + timedelta(hours=6)
    await chain_db.commit()

    # The successor drafted a day in, still building (completed_at
    # unset): its export closes nothing yet, so the windows genuinely
    # overlap — the live shape.
    successor = await _export(chain_db, units=40)
    successor.created_at = first.created_at + timedelta(days=1)
    successor.status = "active"
    await chain_db.commit()

    # The predecessor's twenty, tagged to its campaign — the successor
    # never counts them, open window or not.
    tagged = _tagged_sale(
        TYPHOON,
        20,
        73_900_000.0,
        first.created_at + timedelta(days=2, hours=12),
        first.id,
    )
    # An untagged ten inside BOTH open windows — the heuristic's to
    # keep for each until someone tags it.
    untagged = _sale(
        TYPHOON,
        10,
        73_900_000.0,
        first.created_at + timedelta(days=2, hours=18),
    )
    chain_db.add_all([*tagged, untagged])
    await chain_db.commit()

    counts = await plan_sold_counts(chain_db, [first, successor])
    assert counts[first.id] == 30  # its tagged twenty + the untagged ten
    assert counts[successor.id] == 10  # never the predecessor's tagged twenty

    # The detail burn-down reads the same rule — the surfaces never
    # disagree.
    view_first = await market_presence_view(chain_db, first)
    assert view_first["sold"] == 30
    view_successor = await market_presence_view(chain_db, successor)
    assert view_successor["sold"] == 10


async def test_tagged_sales_stop_at_the_plans_own_sold_out(chain_db):  # noqa: F811
    """The tag outranks the successor-export heuristic but not the
    plan's own sold-out freeze (the 2026-12-17 rule, kept): a tagged
    sale past the successor's export still counts for its plan, one
    past the plan's own sold-out stamp does not (late stragglers
    belong to the ledger's tagging, never the bar) — and none of them
    ever spill into the successor's count."""
    now = utc_now()
    first = await _aged_plan(chain_db, units=20)
    first.status = "finished"
    first.completed_at = first.created_at + timedelta(hours=6)
    first.finished_at = now - timedelta(hours=30)
    await chain_db.commit()
    successor = await _export(chain_db, units=40)
    successor.created_at = first.created_at + timedelta(hours=24)
    successor.status = "sales"
    successor.completed_at = successor.created_at + timedelta(hours=6)
    await chain_db.commit()

    # An untagged five after the successor's export: the heuristic
    # close (the export) drops it from first and the successor keeps
    # it — the untagged residue, unchanged.
    untagged = _sale(
        TYPHOON, 5, 73_900_000.0, first.finished_at - timedelta(hours=6)
    )
    # A tagged fifteen after the export but before the sold-out stamp:
    # the tag overrides the heuristic close — first keeps it.
    override = _tagged_sale(
        TYPHOON,
        15,
        73_900_000.0,
        first.finished_at - timedelta(hours=1),
        first.id,
    )
    # A tagged ten after the sold-out stamp: the freeze stands — the
    # ledger's, not the bar's.
    late = _tagged_sale(
        TYPHOON,
        10,
        73_900_000.0,
        first.finished_at + timedelta(hours=12),
        first.id,
    )
    chain_db.add_all([untagged, *override, *late])
    await chain_db.commit()

    counts = await plan_sold_counts(chain_db, [first, successor])
    assert counts[first.id] == 15  # the override, never the late ten
    assert counts[successor.id] == 5  # the untagged residue alone


# --- The realization projection (#387 slice 4) ---------------------------------------


def test_break_even_composition_reads_the_live_case():
    """The owner's live plan-7 numbers (2026-12-23): the corrected
    basis (43.63M over 40 units, after the attribution fix) at the
    observed Amamake drag — 3.375% per sale, ~1.2% to list — reads a
    break-even the 1,219,000 ask clears, and the campaign's realized
    average stands as the sell-likely target."""
    composition = break_even_composition(
        units=40,
        basis_total=43_627_370.0,
        sale_rate=0.03375,
        listing_rate=0.011996,
        floor_ask=1_219_000.0,
        range_low=None,
        range_high=None,
        realized_average=1_194_000.0,
        book_qty=582.0,
        market_per_day=80.0,
    )
    assert composition["drag"] == pytest.approx(0.045746)
    assert composition["basis_per_unit"] == pytest.approx(43_627_370.0 / 40)
    assert composition["break_even"] == pytest.approx(
        (43_627_370.0 / 40) / (1 - 0.045746)
    )
    assert composition["break_even"] < 1_219_000.0  # the live ask clears it
    assert composition["feasible"] is True
    assert composition["signal_label"] == "realized"
    assert composition["target"] == 1_194_000.0
    assert composition["net_at_target"] == pytest.approx(
        1_194_000.0 * (1 - 0.045746) - 43_627_370.0 / 40
    )
    assert composition["days_to_clear"] == pytest.approx(582.0 / 80.0)


def test_break_even_composition_states_the_infeasible_market():
    """The honest verdict (owner direction 2026-12-23: 'unless of
    course that's not feasible in the market being targeted'): when
    the break-even sits above the market's whole clearing band, the
    target reads None and feasible reads False — the readout states
    plainly that the market cannot clear a positive price."""
    composition = break_even_composition(
        units=40,
        basis_total=90_000_000.0,
        sale_rate=0.03375,
        listing_rate=0.012,
        floor_ask=850_000.0,
        range_low=842_000.0,
        range_high=998_000.0,
        realized_average=None,
        book_qty=2_510.0,
        market_per_day=335.0,
    )
    assert composition["break_even"] == pytest.approx(2_250_000.0 / (1 - 0.04575))
    assert composition["break_even"] > 998_000.0  # above the band's top
    assert composition["feasible"] is False
    assert composition["target"] is None
    assert composition["signal"] == pytest.approx((842_000.0 + 998_000.0) / 2)
    assert composition["signal_label"] == "band"


def test_break_even_composition_degrades_without_observations():
    """Never a guessed number: an unobserved rate (a market with no
    located sales yet) leaves the drag and the break-even None while
    the known facts still read — the target falls to the market's
    signal with its positive-ness unverifiable."""
    composition = break_even_composition(
        units=20,
        basis_total=28_181_393.0,
        sale_rate=None,
        listing_rate=None,
        floor_ask=1_219_000.0,
        range_low=None,
        range_high=None,
        realized_average=1_194_000.0,
        book_qty=None,
        market_per_day=None,
    )
    assert composition["drag"] is None
    assert composition["break_even"] is None
    assert composition["feasible"] is None
    assert composition["target"] == 1_194_000.0  # the signal, unverified
    assert composition["net_at_target"] is None


async def test_expected_returns_refines_the_pin_with_observed_drag(chain_db):  # noqa: F811
    """The Expected column (owner direction 2026-12-23): the
    at-calculation pin — frozen at export — refined by the one piece
    the estimate could not know, the OBSERVED market drag at the
    pinned market. expected_net = profit − sell_value × drag; without
    drag observations the frozen estimate stands gross; without a pin
    the column reads nothing — never a guessed number."""
    structure_id = 1022167642188
    hub = SyncHub(
        kind="structure",
        name="Test Structure Market",
        region_id=None,
        location_id=structure_id,
        enabled=True,
        is_seed=False,
    )
    chain_db.add(hub)
    await chain_db.flush()

    pinned = await _aged_plan(chain_db)
    pinned.market_json = json.dumps({"id": hub.id, "kind": "structure"})
    no_market = await _aged_plan(chain_db)
    no_pin = await _aged_plan(chain_db)
    chain_db.add_all(
        [
            BuildPlanMarketReading(
                plan_id=pinned.id,
                kind="calculation",
                wave_index=None,
                sell_per=1_000_000.0,
                sell_value=20_000_000.0,
                profit=5_000_000.0,
            ),
            BuildPlanMarketReading(
                plan_id=no_market.id,
                kind="calculation",
                wave_index=None,
                sell_per=900_000.0,
                sell_value=9_000_000.0,
                profit=1_000_000.0,
            ),
        ]
    )
    # The observed drag at the pinned market: a located sale (10M
    # proceeds) with its 5% tax pair, and an order (11M value) with
    # its 1% placement fee pair.
    sale_date = utc_now() - timedelta(days=1)
    sale = _sale(TYPHOON, 10, 1_000_000.0, sale_date)
    sale.location_id = structure_id
    issue_date = utc_now() - timedelta(days=2)

    def _entry(ref_type: str, amount: float, date):
        return WalletJournal(
            owner_type="corporation",
            owner_id=CORP,
            division=1,
            entry_id=next(_entry_seq),
            date=date,
            ref_type=ref_type,
            description="fee",
            reason=None,
            amount=amount,
            balance=0.0,
            context_id=None,
            first_party_id=CORP,
            second_party_id=None,
        )

    chain_db.add_all(
        [
            sale,
            _entry("transaction_tax", -500_000.0, sale_date),
            _listing(
                7005,
                price=1_100_000.0,
                volume_remain=10,
                volume_total=10,
                location_id=structure_id,
                issued=issue_date,
            ),
            _entry("brokers_fee", -77_000.0, issue_date),
            _entry("market_provider_tax", -33_000.0, issue_date),
        ]
    )
    await chain_db.commit()

    expected = await expected_returns_view(chain_db, [pinned, no_market, no_pin])

    # The pinned plan: 5M frozen profit − 20M × the observed 6% drag.
    assert expected[pinned.id]["drag"] == pytest.approx(0.06)
    assert expected[pinned.id]["profit"] == 5_000_000.0
    assert expected[pinned.id]["expected_net"] == pytest.approx(
        5_000_000.0 - 20_000_000.0 * 0.06
    )
    # No drag observed at the unpinned market: the estimate stands gross.
    assert expected[no_market.id]["drag"] is None
    assert expected[no_market.id]["expected_net"] == 1_000_000.0
    # No pin: nothing, never a guess.
    assert expected[no_pin.id] is None


def test_projection_reads_the_working_case():
    """The owner's live numbers (plan 2): 50 units, 19 sold for
    22.27M at a 1.172M average against a 27.23M cost basis — the
    potential at full sell-through, the wallet-basis recovery, the
    break-even in units-from-here, and the rate-based timelines."""
    from datetime import datetime as _dt

    anchor = _dt(2026, 12, 17, 12, 0, 0)
    projection = sales_projection(
        units=50,
        sold=19,
        proceeds=22_268_000.0,
        per_day=5.7,
        costs=27_233_057.0,
        now=anchor,
    )
    assert projection is not None
    # The price: this campaign's realized average.
    assert projection["price"] == pytest.approx(22_268_000.0 / 19)
    # The potential: the full sell-through minus the cost basis.
    assert projection["potential_net"] == pytest.approx(
        50 * (22_268_000.0 / 19) - 27_233_057.0
    )
    # The wallet-basis recovery: the sales money over the basis.
    assert projection["recovery"] == pytest.approx(
        22_268_000.0 / 27_233_057.0 * 100.0
    )
    # Break even: reachable, not yet passed — the units from here and
    # the date at the rate.
    assert projection["breakeven_reachable"] is True
    assert projection["breakeven_passed"] is False
    assert projection["breakeven_remaining_units"] == pytest.approx(
        (27_233_057.0 - 22_268_000.0) / (22_268_000.0 / 19)
    )
    assert projection["breakeven_in_days"] == pytest.approx(
        (27_233_057.0 - 22_268_000.0) / (22_268_000.0 / 19) / 5.7
    )
    assert projection["breakeven_at"] == anchor + timedelta(
        days=projection["breakeven_in_days"]
    )
    # Full realization: the remaining units over the rate.
    assert projection["remaining_units"] == 31
    assert projection["full_in_days"] == pytest.approx(31 / 5.7)
    assert projection["full_at"] == anchor + timedelta(days=31 / 5.7)


def test_projection_never_reaches_break_even():
    """The owner's plan/1 shape: the cost basis exceeds the full
    sell-through at the realized average — break even needs more
    OUTPUT than the plan builds, stated plainly (a projected loss,
    reachable=False), and the sold-past-target edge reads zero
    remaining."""
    projection = sales_projection(
        units=20,
        sold=24,
        proceeds=26_626_000.0,
        per_day=4.0,
        costs=24_854_891.0,
    )
    assert projection is not None
    assert projection["breakeven_reachable"] is False
    # Break even needs more output than the plan builds.
    assert projection["breakeven_units"] == pytest.approx(
        24_854_891.0 / (26_626_000.0 / 24)
    )
    assert projection["breakeven_units"] > 20
    # The potential is negative — the never-reaches verdict.
    assert projection["potential_net"] < 0
    # Over-sold: zero remaining, no full-realization timeline.
    assert projection["remaining_units"] == 0
    assert projection["full_in_days"] is None
    assert projection["full_at"] is None


def test_projection_degrades_without_its_bases():
    """Never a guessed number: no price basis (nothing sold, no floor
    ask) reads None; without a rate the date slots read None while
    the potential and break-even units still compose; a passed
    break-even (the wallet covers the basis) reads the flag and no
    timeline."""
    # Nothing sold, no floor ask: no price, no projection.
    assert (
        sales_projection(
            units=10, sold=0, proceeds=0.0, per_day=None, costs=1_000_000.0
        )
        is None
    )
    # Nothing sold but a floor ask prices the remaining stock; no
    # rate, so the timelines stay None.
    projection = sales_projection(
        units=10,
        sold=0,
        proceeds=0.0,
        per_day=None,
        costs=5_000_000.0,
        fallback_price=1_000_000.0,
    )
    assert projection["price"] == 1_000_000.0
    assert projection["potential_net"] == pytest.approx(5_000_000.0)
    assert projection["breakeven_units"] == pytest.approx(5.0)
    assert projection["breakeven_in_days"] is None
    assert projection["breakeven_at"] is None
    assert projection["full_in_days"] is None
    # The wallet already covers the basis: passed, no break-even
    # timeline, the full timeline still projects.
    projection = sales_projection(
        units=10, sold=8, proceeds=9_000_000.0, per_day=2.0, costs=5_000_000.0
    )
    assert projection["breakeven_passed"] is True
    assert projection["breakeven_in_days"] is None
    assert projection["remaining_units"] == 2
    assert projection["full_in_days"] == pytest.approx(1.0)


async def test_sell_rate_excludes_noise(chain_db):  # noqa: F811
    """The association discipline: buys, other types' sales, and sales
    before the plan exported never enter the burn-down."""
    plan = await _aged_plan(chain_db)
    now = utc_now()
    chain_db.add_all(
        [
            _sale(TYPHOON, 10, 73_900_000.0, now - timedelta(hours=2)),
            # A material buy, a material sale, and a pre-plan campaign
            # sale — all out of the curve.
            _sale(TYPHOON, 5, 70_000_000.0, now - timedelta(days=10)),
            _sale(CARBIDE, 500, 400.0, now - timedelta(hours=1)),
            _sale(TYPHOON, 3, 70_000_000.0, now - timedelta(hours=1), is_buy=True),
        ]
    )
    await chain_db.commit()

    rate = await sell_rate(
        chain_db, CORP, TYPHOON, since=plan.created_at
    )

    assert rate is not None
    assert rate.sold == 10


async def test_sell_rate_never_sold(chain_db):  # noqa: F811
    """Nothing sold: the honest None, never a fabricated rate."""
    await _aged_plan(chain_db)

    assert await sell_rate(chain_db, CORP, TYPHOON) is None
    # A corporation the plan doesn't carry reads nothing too.
    assert await sell_rate(chain_db, None, TYPHOON) is None


async def test_market_presence_reads_the_sold_half(chain_db):  # noqa: F811
    """The block (the 2026-12-23 rework): the plan's own burn-down —
    sold, proceeds, the realized rate, the curve. The listed half is
    gone from the plan's tab (owner direction: the corp's live orders
    are the market's state, not one plan's — Analytics owns them), so
    another campaign's orders of the same type never render here."""
    plan = await _aged_plan(chain_db)
    now = utc_now()
    chain_db.add_all(
        [
            _sale(TYPHOON, 8, 73_900_000.0, now - timedelta(hours=24)),
            _sale(TYPHOON, 7, 73_900_000.0, now - timedelta(hours=22)),
            _sale(TYPHOON, 5, 73_100_000.0, now - timedelta(hours=19)),
            # Another campaign's live order of the same type: never a
            # plan-tab fact anymore.
            _listing(7001, volume_remain=24, volume_total=25),
        ]
    )
    await chain_db.commit()

    view = await market_presence_view(chain_db, plan)

    assert view is not None
    assert view["sold"] == 20
    assert view["proceeds"] == 15 * 73_900_000.0 + 5 * 73_100_000.0
    assert view["per_hour"] == 4.0
    assert "listings" not in view
    assert "listed_qty" not in view
    # The burn-down curve renders as SVG with both series.
    assert "Sold (cumulative)" in str(view["chart_svg"])
    assert f"Plan output ({plan.units})" in str(view["chart_svg"])


async def test_market_presence_sold_only_and_empty(chain_db):  # noqa: F811
    """Sold-only works before the orders sync landed (the issue's
    slicing); nothing sold on a pre-build plan renders no block."""
    plan = await _aged_plan(chain_db)
    now = utc_now()
    chain_db.add(_sale(TYPHOON, 20, 73_900_000.0, now - timedelta(hours=5)))
    await chain_db.commit()

    sold_only = await market_presence_view(chain_db, plan)

    assert sold_only is not None
    assert sold_only["sold"] == 20

    # A fresh plan with no sales renders nothing.
    fresh = await _export(chain_db)
    assert await market_presence_view(chain_db, fresh) is None


@respx.mock
async def test_plan_market_tab_renders_the_block(client, chain_db):  # noqa: F811
    """The Market tab carries the block beside the realized ledger:
    the sold and rate tiles and the burn-down curve — the listings
    table never renders on the plan's tab (owner direction
    2026-12-23)."""
    await _login_director(client)
    _mock_director()
    plan = await _aged_plan(chain_db)
    now = utc_now()
    chain_db.add_all(
        [
            _sale(TYPHOON, 8, 73_900_000.0, now - timedelta(hours=24)),
            _sale(TYPHOON, 7, 73_900_000.0, now - timedelta(hours=22)),
            _sale(TYPHOON, 5, 73_100_000.0, now - timedelta(hours=19)),
            _listing(7001, volume_remain=24, volume_total=25),
            UniverseLocation(
                location_id=STATION, kind="station", name="Jita IV - Moon 4"
            ),
        ]
    )
    await chain_db.commit()

    page = await client.get(f"/plans/{plan.id}", params={"tab": "market"})

    assert page.status_code == 200
    assert "Burn-down" in page.text
    assert "Listings &amp; burn-down" not in page.text
    assert "Realized sell rate" in page.text
    # 20 of 20 sold, the rate tile, the curve's series.
    assert '>20 <span class="muted">of 20</span>' in page.text
    assert "4.0/h" in page.text
    assert "Sold (cumulative)" in page.text
    # The listings table is Analytics' surface now — never here.
    assert "Expires" not in page.text
    assert "Listed now" not in page.text


# --- #190: the target-count suggestion (sell_through_view) ---------------------


def _hub(region_id: int = 10000002) -> HubRow:
    return HubRow(
        id=1,
        kind="region",
        name="The Forge",
        region_id=region_id,
        location_id=None,
        enabled=True,
        is_seed=True,
        hub_system="Jita",
        system_name=None,
    )


def _candle(
    type_id: int,
    day,
    volume: int,
    *,
    region_id: int = 10000002,
) -> MarketHistory:
    return MarketHistory(
        region_id=region_id,
        type_id=type_id,
        date=day,
        average=1.0,
        highest=1.0,
        lowest=1.0,
        order_count=10,
        volume=volume,
    )


def _book_order(
    order_id: int,
    *,
    type_id: int = TYPHOON,
    volume: int = 400,
    price: float = 100.0,
    region_id: int = 10000002,
) -> MarketOrder:
    return MarketOrder(
        order_id=order_id,
        region_id=region_id,
        type_id=type_id,
        location_id=STATION,
        is_buy_order=False,
        price=price,
        volume_remain=volume,
        volume_total=volume,
        min_volume=1,
        range="region",
        issued=utc_now() - timedelta(days=1),
        duration=90,
    )


async def test_sell_through_market_pace_without_sales(chain_db):  # noqa: F811
    """No sales history: the suggestion follows the market's own
    velocity — a ceiling to discount, flagged as such — with the book's
    saturation context."""
    today = utc_now().date()
    chain_db.add_all(
        [
            _candle(TYPHOON, today - timedelta(days=i), 100)
            for i in range(10)
        ]
        + [_book_order(7101)]
    )
    await chain_db.commit()

    view = await sell_through_view(chain_db, CORP, _hub(), TYPHOON)

    assert view is not None
    assert view["at_market_pace"] is True
    # 10 candles × 100 over the window.
    assert view["market_per_day"] == pytest.approx(1000 / 30)
    assert view["market_days"] == 10
    assert view["book_qty"] == 400
    # The book clears in 12 days at the market's window-averaged pace.
    assert view["book_days"] == pytest.approx(12.0)
    # 3-day horizon at the market's pace: 1000/30 × 3 → 100.
    assert view["suggested"] == 100


async def test_sell_through_realized_wins_over_market(chain_db):  # noqa: F811
    """With sales history the corporation's own pace drives the
    suggestion (the owner's worked example: 20 sold in 5 hours →
    4/hour → a 3-day target is 24 × 3 × 4 = 288), the market velocity
    staying as context."""
    today = utc_now().date()
    now = utc_now()
    chain_db.add_all(
        [
            _sale(TYPHOON, 8, 73_900_000.0, now - timedelta(hours=5)),
            _sale(TYPHOON, 7, 73_900_000.0, now - timedelta(hours=3)),
            _sale(TYPHOON, 5, 73_100_000.0, now),
        ]
        + [_candle(TYPHOON, today - timedelta(days=i), 100) for i in range(10)]
        + [_book_order(7101)]
    )
    await chain_db.commit()

    view = await sell_through_view(chain_db, CORP, _hub(), TYPHOON)

    assert view is not None
    assert view["at_market_pace"] is False
    assert view["per_day"] == 96.0  # 20 over the 5-hour span → 4/hour
    assert view["suggested"] == 288  # the owner's worked example
    assert view["market_per_day"] == pytest.approx(1000 / 30)  # context stays


async def test_sell_through_nothing_holds(chain_db):  # noqa: F811
    """Neither a realized rate nor candles nor a book: no suggestion
    renders (None), never a fabricated number."""
    assert await sell_through_view(chain_db, CORP, _hub(), TYPHOON) is None
    # No market selected either: the same honest None.
    assert await sell_through_view(chain_db, CORP, None, TYPHOON) is None


@respx.mock
async def test_planner_target_stepper_carries_the_suggestion(
    client, planner_db  # noqa: F811
):
    """The planner entry surfaces the suggestion beside the target
    stepper (#190): the market-pace ceiling without sales history, the
    realized rate with it — advisory only, never applied to the count."""
    from tests.test_planner_routes import _login

    today = utc_now().date()
    planner_db.add_all(
        [_candle(644, today - timedelta(days=i), 100) for i in range(10)]
        + [_book_order(7102, type_id=644)]
    )
    await planner_db.commit()
    await _login(client)

    page = await client.get("/planner", params={"target": 644, "qty": 10})

    assert page.status_code == 200
    assert "Sell-through" in page.text
    assert "market trades 33/day at The Forge — Jita" in page.text
    assert "traded 10 of the last 30 days" in page.text
    assert "book 400 on the sell side" in page.text
    # The suggestion: the market's window-averaged pace, flagged as such.
    assert "<b>100</b> — the 3-day horizon at the market's 30-day pace" in page.text
    assert "Advisory only" in page.text
    # The stepper's count stays the owner's: 10, not 300.
    assert 'value="10"' in page.text

    # Sales history lands: the realized rate takes over (the owner's
    # worked example: 20 sold across a 5-hour span → 4/hour → 96/day).
    now = utc_now()
    planner_db.add_all(
        [
            WalletTransaction(
                owner_type="corporation",
                owner_id=98000001,
                division=1,
                transaction_id=710_001,
                journal_ref_id=None,
                type_id=644,
                is_buy=False,
                quantity=8,
                unit_price=73_900_000.0,
                client_id=None,
                date=now - timedelta(hours=5),
            ),
            WalletTransaction(
                owner_type="corporation",
                owner_id=98000001,
                division=1,
                transaction_id=710_002,
                journal_ref_id=None,
                type_id=644,
                is_buy=False,
                quantity=7,
                unit_price=73_900_000.0,
                client_id=None,
                date=now - timedelta(hours=3),
            ),
            WalletTransaction(
                owner_type="corporation",
                owner_id=98000001,
                division=1,
                transaction_id=710_003,
                journal_ref_id=None,
                type_id=644,
                is_buy=False,
                quantity=5,
                unit_price=73_100_000.0,
                client_id=None,
                date=now,
            ),
        ]
    )
    await planner_db.commit()

    page = await client.get("/planner", params={"target": 644, "qty": 10})

    assert "realized 96/day (20 sold in 5 h)" in page.text
    assert "<b>288</b> — the 3-day horizon at your realized rate" in page.text


# --- #362's last remainder: the markets-to-target comparison ------------------


def _hub_row(hub_id: int, kind: str, name: str, *, region_id=None, location_id=None):
    from app.markets import HubRow

    return HubRow(
        id=hub_id,
        kind=kind,
        name=name,
        region_id=region_id,
        location_id=location_id,
        enabled=True,
        is_seed=False,
        hub_system=None,
        system_name=None,
    )


@respx.mock
async def test_markets_to_target_compares_hubs(chain_db, monkeypatch):  # noqa: F811
    """The comparison (owner direction 2026-12-15: "markets to target
    for sale"): one type across every enabled hub — the floor ask it
    would list against, the traded pace, the book's saturation — best
    paying first, unpriced books last. A structure hub reads its book
    but not its candles (history is region-keyed); disabled hubs never
    render."""
    today = utc_now().date()
    chain_db.add_all(
        [
            # Jita: cheap ask, deep book, fast pace.
            MarketOrder(
                order_id=7_300, region_id=10000002, type_id=TYPHOON,
                location_id=STATION, is_buy_order=False, price=70_000_000.0,
                volume_remain=100, volume_total=100, min_volume=1,
                range="region", issued=utc_now() - timedelta(days=1), duration=90,
            ),
            *[MarketHistory(
                region_id=10000002, type_id=TYPHOON,
                date=today - timedelta(days=i),
                average=70_000_000.0, highest=75_000_000.0,
                lowest=65_000_000.0, order_count=50, volume=100,
            ) for i in range(10)],
            # Amarr: the better ask, thin book, slower pace.
            MarketOrder(
                order_id=7_301, region_id=10000043, type_id=TYPHOON,
                location_id=STATION, is_buy_order=False, price=80_000_000.0,
                volume_remain=10, volume_total=10, min_volume=1,
                range="region", issued=utc_now() - timedelta(days=1), duration=90,
            ),
            *[MarketHistory(
                region_id=10000043, type_id=TYPHOON,
                date=today - timedelta(days=i),
                average=80_000_000.0, highest=85_000_000.0,
                lowest=75_000_000.0, order_count=5, volume=20,
            ) for i in range(10)],
        ]
    )
    await chain_db.commit()

    from app import presence

    hubs = [
        _hub_row(1, "region", "The Forge", region_id=10000002),
        _hub_row(2, "region", "Domain", region_id=10000043),
        _hub_row(3, "structure", "Amamake - Test", location_id=STATION),
        _hub_row(4, "region", "Heimatar", region_id=10000030),  # no book
        _hub_row(5, "region", "Metropolis", region_id=10000042),  # disabled
    ]
    hubs[4].enabled = False

    async def _fake_hub_rows(db):
        return hubs

    monkeypatch.setattr(presence, "hub_rows", _fake_hub_rows)

    rows = await presence.markets_to_target_view(chain_db, TYPHOON)

    assert [row["hub_label"] for row in rows] == [
        "Domain",  # the 80M ask pays best
        "The Forge",  # then the 70M ask
        "Amamake - Test",  # structure: unpriced book reads after... wait,
        "Heimatar",  # Heimatar has no ask either — name order among unpriced
    ]
    priced = {row["hub_label"]: row for row in rows}
    assert priced["Domain"]["floor_ask"] == 80_000_000.0
    assert priced["Domain"]["book_qty"] == 10
    assert priced["Domain"]["market_per_day"] == pytest.approx(200 / 30)
    assert priced["Domain"]["book_days"] == pytest.approx(1.5)
    assert priced["The Forge"]["market_per_day"] == pytest.approx(1000 / 30)
    assert priced["The Forge"]["book_days"] == pytest.approx(3.0)
    assert priced["The Forge"]["range_low"] == 70_000_000.0
    # The structure hub: book reads, candles can't.
    assert priced["Amamake - Test"]["floor_ask"] is None
    assert priced["Amamake - Test"]["market_per_day"] is None
    assert priced["Amamake - Test"]["is_structure"] is True
    # The disabled hub never rendered.
    assert all(row["hub_label"] != "Metropolis" for row in rows)


@respx.mock
async def test_markets_to_target_types_union(client, chain_db):  # noqa: F811
    """The section's type list: live sell listings plus completed
    plans' outputs, deduped, with the listing/plan context badges."""
    await _login_director(client)
    _mock_director()
    plan = await _aged_plan(chain_db)
    plan.status = "sales"
    plan.completed_at = utc_now() - timedelta(days=1)
    await chain_db.commit()
    chain_db.add_all(
        [
            _listing(7_400, type_id=TYPHOON, volume_remain=24, volume_total=25),
            # The plan's target type IS the listed type — deduped to
            # one entry carrying both contexts.
            _listing(7_401, type_id=TYPHOON, volume_remain=6, volume_total=30,
                     price=74_000_000.0),
        ]
    )
    await chain_db.commit()

    entries = await markets_to_target_types(chain_db, CORP)

    assert len(entries) == 1
    entry = entries[0]
    assert entry["type_id"] == TYPHOON
    assert entry["listed_qty"] == 30  # 24 + 6 across the two orders
    assert entry["listed_orders"] == 2
    # The bounded campaign context (owner direction 2026-12-17): one
    # count, never per-plan chips — the drill-down carries them.
    assert entry["plan_count"] == 1
    assert entry["plan_units"] == plan.units
    # Every enabled hub compared (the seeded The Forge at minimum).
    assert entry["rows"]
    assert any(row["hub_label"] for row in entry["rows"])


@respx.mock
async def test_markets_to_target_types_empty(chain_db):  # noqa: F811
    """Nothing to sell — no listings, no finished plans — the section
    renders nothing (the honest absence)."""
    assert await markets_to_target_types(chain_db, CORP) == []
    assert await markets_to_target_types(chain_db, None) == []


@respx.mock
async def test_markets_to_target_bounds_the_delivery_window(chain_db):  # noqa: F811
    """#owner 2026-12-17: the plan half of the type list reads the
    last 30 days of deliveries — an older completion drops off, and
    its live listings keep the type present through the listed half
    (a current fact, never windowed) with no campaign chip, so the
    section stays bounded over the long term."""
    plan = await _aged_plan(chain_db)
    plan.status = "finished"
    plan.completed_at = utc_now() - timedelta(days=40)
    await chain_db.commit()

    # No listings either: the old completion surfaces nothing.
    entries = await markets_to_target_types(chain_db, CORP)
    assert entries == []

    # Live listings keep the type present — without the chip.
    chain_db.add(
        _listing(7_420, type_id=TYPHOON, volume_remain=5, volume_total=5)
    )
    await chain_db.commit()
    entries = await markets_to_target_types(chain_db, CORP)
    assert [entry["type_id"] for entry in entries] == [TYPHOON]
    assert entries[0]["plan_count"] == 0
    assert entries[0]["plan_units"] == 0


@respx.mock
async def test_hauling_deliveries_render_markets_to_target(client, chain_db):  # noqa: F811
    """The deliveries section (moved from the analytics page to the
    Hauling screen's Deliveries tab, owner direction 2026-12-24): the
    type heading with its context badges, the hub table best-paying
    first, and the honest unpriced-book state."""
    await _login_director(client)
    _mock_director()
    plan = await _aged_plan(chain_db)
    plan.status = "sales"
    plan.completed_at = utc_now() - timedelta(days=1)
    await chain_db.commit()
    chain_db.add(_listing(7_410, type_id=TYPHOON, volume_remain=24, volume_total=25))
    await chain_db.commit()

    page = await client.get("/plans/hauling", params={"tab": "deliveries"})

    assert page.status_code == 200
    assert "Floor ask" in page.text
    assert "Book clears in" in page.text
    # The type heading carries the listing badge and the BOUNDED
    # campaign context — one linked count (owner direction
    # 2026-12-17), never per-plan chips.
    assert "24 listed across 1 order" in page.text
    assert (
        f'href="/markets/analytics?target={TYPHOON}"' in page.text
    )
    assert f"1 plan · {plan.units:,} units delivered · last 30 days" in page.text
