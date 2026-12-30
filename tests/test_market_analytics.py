"""The market analytics dashboard (M17's aggregation layer, owner
direction 2026-12-15): realized P&L cross-plan — the totals tiles,
the per-plan rows with drill-down into each plan's Market tab, and
the wallet flow chart migrated from /corp/wallets (the wallets page
keeps balances, journal, and reconciliation). The per-plan
granularity's own surface (the Market tab's realized tiles) rides
along: the dense ledger line gave way to the tile row. The per-item
view (#363) tests the attribution rule of record: transactions join →
node tag → target-type fallback, expenses never falling back."""

import re
from datetime import timedelta

import respx
from sqlalchemy import select

from app.db import utc_now
from app.models import BuildPlanNode, CorpMarketOrder, WalletTransaction
from app.wallet import (
    dismiss_entry,
    per_item_view,
    realized_pl_series,
    tag_entry,
)
from tests.test_corp_wallets import (  # noqa: F401
    _login_with_main,
    _mock_common,
    _seed_wallet_world,
)
from tests.test_planner_chain import (  # noqa: F401  (fixture)
    CARBIDE,
    FUEL,
    TYPHOON,
    chain_db,
)
from tests.test_planner_plan import planner_db  # noqa: F401  (fixture)
from tests.test_plans_correlation import CORP  # noqa: F401
from tests.test_wallet_tagging import (  # noqa: F401
    _entry_seq,
    _login_director,
    _mock_director,
    _row,
    _seed_route_world,
)


async def test_markets_analytics_requires_auth(client):
    response = await client.get("/markets/analytics", follow_redirects=False)
    assert response.status_code == 302


@respx.mock
async def test_markets_analytics_composes_the_plans(client, chain_db):  # noqa: F811
    """The seeded ledger world composes: the totals tiles, the plan
    row with its drill-down into the Market tab, the migrated flow
    chart, and — on the plan itself — the realized tiles replacing
    the dense one-line readout. The wallets page no longer carries
    the chart."""
    await _login_director(client)
    _mock_director()
    plan, fuel_job, expense, sale = await _seed_route_world(client, chain_db)
    await tag_entry(
        chain_db, CORP, division=1, entry_id=expense.entry_id, plan_id=plan.id
    )
    await tag_entry(
        chain_db, CORP, division=1, entry_id=sale.entry_id, plan_id=plan.id
    )
    await chain_db.commit()

    page = await client.get("/markets/analytics")

    assert page.status_code == 200
    assert "Market Analytics" in page.text
    # The nav carries the new child under the Market group.
    assert 'href="/markets/analytics"' in page.text
    # The totals tiles.
    assert "Net realized" in page.text
    assert "250.00 M" in page.text  # the tagged sale
    # The plan-attributed P&L chart renders — the page's headline
    # (owner direction 2026-12-17: the wallet's total-movement graph
    # moved to the corporation wallets page; the analytics dashboard
    # keeps the plan-attributed lens alone).
    assert page.text.count("data-wallet-chart") == 1
    assert "Plan P&L over time" in page.text
    assert "Wallet flow — every entry" not in page.text
    # The per-plan row drills into the plan's Market tab.
    assert (
        f'href="/plans/{plan.id}?tab=market#realized-ledger"' in page.text
    )
    # #530: the listing column — the listed markets when the
    # campaign's output is up, the ideal market when it is not.
    assert ">Market</th>" in page.text
    # The migrated flow chart renders (the seeded journal buckets).
    assert "data-wallet-chart" in page.text

    # The plan's own Market tab carries the realized tiles — #565: the
    # expenses tile reads tagged plus imputed (the raw-material
    # accounting), never the tagged share alone.
    detail = await client.get(f"/plans/{plan.id}", params={"tab": "market"})
    assert "Net realized" in detail.text
    assert "Returns tagged" in detail.text
    assert "Expenses" in detail.text
    assert "Tagged expenses" not in detail.text

    # The wallets page carries the total-movement lens (owner
    # direction 2026-12-17) — its only home since the analytics move.
    wallets = await client.get("/corp/wallets")
    assert "data-wallet-chart" in wallets.text


@respx.mock
async def test_realized_pl_series_buckets_the_ledger(client, chain_db):  # noqa: F811
    """The plan-attributed P&L over time (#362's slice): the fee
    entries and the tagged wallet entries bucket by their journal
    dates — the dismissed never count, and an archived plan's record
    still does (the historical read; its claims freeze, its tags
    stay)."""
    await _login_director(client)
    _mock_director()
    plan, fuel_job, expense, sale = await _seed_route_world(client, chain_db)
    noise = _row(next(_entry_seq), -777.0)
    chain_db.add(noise)
    await tag_entry(
        chain_db, CORP, division=1, entry_id=expense.entry_id, plan_id=plan.id
    )
    await tag_entry(
        chain_db, CORP, division=1, entry_id=sale.entry_id, plan_id=plan.id
    )
    await dismiss_entry(chain_db, CORP, division=1, entry_id=noise.entry_id)
    await chain_db.commit()

    series = await realized_pl_series(chain_db, CORP)

    assert series is not None
    assert series["size"] == "day"
    revenue = sum(bucket["revenue"] for bucket in series["buckets"])
    expense_total = sum(bucket["expense"] for bucket in series["buckets"])
    net = sum(bucket["net"] for bucket in series["buckets"])
    # The tagged sale is the revenue; the tagged expense plus the
    # claimed fee pair is the expense; the dismissed noise never
    # counts.
    assert revenue == 250_000_000.0
    assert expense_total == 50_000_000.0 + 110.0
    assert net == 250_000_000.0 - 50_000_000.0 - 110.0

    # Archiving the plan changes nothing — the record still reads.
    plan.status = "archived"
    plan.archived_at = utc_now()
    await chain_db.commit()
    again = await realized_pl_series(chain_db, CORP)
    assert sum(bucket["net"] for bucket in again["buckets"]) == net


def test_flow_series_locks_to_the_full_window():
    """#owner 2026-12-17: the charts cover the last 30 days, always
    scaled to the full window — every bucket from the window's start
    to the newest entry renders, zero-filled where nothing landed
    (sparse data reads at its true position, never stretched across
    the axis), and entries older than the window stay out."""
    from datetime import date, datetime, timedelta

    from app.wallet import _flow_series

    newest = datetime(2026, 12, 17, 12)
    series = _flow_series(
        [
            (newest - timedelta(days=40), 100.0),  # outside the window
            (newest - timedelta(days=5), -50.0),
            (newest, 250.0),
        ],
        30,
    )
    assert series["size"] == "day"
    assert series["first"] == date(2026, 11, 18)  # newest − 29 days
    assert series["last"] == date(2026, 12, 17)
    assert len(series["buckets"]) == 30
    nonzero = [b for b in series["buckets"] if b["revenue"] or b["expense"]]
    assert len(nonzero) == 2  # the 40-day-old entry never entered
    assert sum(b["revenue"] for b in series["buckets"]) == 250.0
    assert sum(b["expense"] for b in series["buckets"]) == 50.0


@respx.mock
async def test_markets_analytics_target_drill_down(client, chain_db):  # noqa: F811
    """The commodity drill-down (owner direction 2026-12-17): the
    markets-to-target chips link here with ?target=<type_id>; the
    per-plan rows filter to the campaigns that delivered that
    commodity, the totals aggregate the filtered set, the sort links
    carry the filter, and the clear link restores the full table.
    Unknown ids read the honest empty filter; garbage drops the
    filter silently."""
    await _login_director(client)
    _mock_director()
    plan, fuel_job, expense, sale = await _seed_route_world(client, chain_db)
    await tag_entry(
        chain_db, CORP, division=1, entry_id=expense.entry_id, plan_id=plan.id
    )
    plan.status = "sales"
    plan.completed_at = utc_now()
    await chain_db.commit()

    page = await client.get("/markets/analytics", params={"target": 644})

    assert page.status_code == 200
    # The prominent filtered indicator (owner direction 2026-12-17):
    # the badge, the why, and the ✕ Clear filter chip stripping the
    # ?target= from the URL.
    assert "Filtered — the campaigns that delivered this commodity." in (
        page.text
    )
    assert ">✕ Clear filter</a>" in page.text
    assert 'title="Clear the commodity filter — show every plan."' in page.text
    # The rows filtered to the commodity; the sort links carry the target.
    assert plan.name in page.text
    assert "target=644&amp;sort=plan&amp;dir=asc" in page.text
    # The totals tile names the filtered set.
    assert "Net realized · 1 plan" in page.text

    # With an active sort, the clear control keeps the sort and drops
    # only the target param (the bare sort=net reads ascending — the
    # app-wide convention — and the clear link preserves exactly
    # that).
    sorted_view = await client.get(
        "/markets/analytics", params={"target": 644, "sort": "net"}
    )
    href = re.search(r'href="([^"]+)"[^>]*>✕ Clear filter', sorted_view.text)
    assert href.group(1) == "/markets/analytics?sort=net&amp;dir=asc"

    # The unfiltered page carries no filter line (the chip's hover
    # names the drill-down; the clear chip is the marker).
    full = await client.get("/markets/analytics")
    assert "✕ Clear filter" not in full.text

    # An unknown type: the honest filtered-empty read (no tiles).
    other = await client.get("/markets/analytics", params={"target": 999999})
    assert other.status_code == 200
    assert "No realized data yet" in other.text

    # Garbage drops the filter silently.
    garbage = await client.get("/markets/analytics", params={"target": "abc"})
    assert garbage.status_code == 200
    assert "✕ Clear filter" not in garbage.text


@respx.mock
async def test_markets_analytics_keeps_the_archived_record(
    client, chain_db  # noqa: F811
):
    """Archived plans stay on the dashboard — their rows are the
    historical record it exists to read; plans with nothing realized
    stay off. An archived row's P&L reads FINAL (#387 slice 5): the
    retirement is the campaign's last word, a badge + fixed-template
    hover (the no-composed-prose rule), never a sentence."""
    from tests.test_wallet_tagging import _export_route

    await _login_director(client)
    _mock_director()
    plan, fuel_job, expense, sale = await _seed_route_world(client, chain_db)
    await tag_entry(
        chain_db, CORP, division=1, entry_id=expense.entry_id, plan_id=plan.id
    )
    plan.status = "archived"
    plan.archived_at = utc_now()
    await chain_db.commit()
    # A working plan beside it (plan 2's shape — the sell-down case):
    # realized, still tracking, its net NEVER final.
    working_id = await _export_route(client)
    await tag_entry(
        chain_db, CORP, division=1, entry_id=sale.entry_id, plan_id=working_id
    )
    await chain_db.commit()

    page = await client.get("/markets/analytics")

    assert page.status_code == 200
    assert plan.name in page.text
    assert ">Archived<" in page.text
    # The final marker: exactly the archived row carries it, with the
    # fixed-template hover naming the retirement's rule.
    assert page.text.count('class="badge pnl-final"') == 1
    assert ">final</span>" in page.text
    assert "archived plans accept no new tags" in page.text
    assert "campaign's last word" in page.text


@respx.mock
async def test_markets_analytics_empty_state(client, chain_db):  # noqa: F811
    """Nothing realized yet: the honest empty state, no tiles, no
    chart, no rows."""
    await _login_director(client)
    _mock_director()

    page = await client.get("/markets/analytics")

    assert page.status_code == 200
    assert "No realized data yet" in page.text
    assert "Net realized" not in page.text
    assert "data-wallet-chart" not in page.text


@respx.mock
async def test_corp_wallets_page_renders_the_flow_chart(
    client, db_session  # noqa: F811
):
    """The chart's home (owner direction 2026-12-17: the analytics
    dashboard's total-movement graph moved back to the corporation
    wallets page): the legend, the SVG with its hit lanes (aria labels
    carrying every series' value — the keyboard/screen-reader
    readout), and the same buckets the wallets read always rendered.
    The analytics page keeps the plan-attributed P&L chart only."""
    await _login_with_main(client, db_session)
    await _seed_wallet_world(db_session)
    _mock_common()

    wallets = await client.get("/corp/wallets")

    assert wallets.status_code == 200
    assert "data-wallet-chart" in wallets.text
    assert ">Revenue</span>" in wallets.text
    # The fee day: 57.6M + 4.1M expenses, no revenue.
    assert "net -61.7M Ƶ" in wallets.text
    # The contract day: +250M revenue, -50M donation.
    assert "net +200.0M Ƶ" in wallets.text
    assert "/static/wallet-chart.js" in wallets.text

    # The analytics page no longer carries the total-movement lens —
    # with no plans realized there is no flow chart on it at all.
    analytics = await client.get("/markets/analytics")
    assert analytics.status_code == 200
    assert "Wallet flow — every entry" not in analytics.text
    assert "/static/wallet-chart.js" not in analytics.text


# --- #363: the per-item attribution rule --------------------------------------


async def _tagged_world(client, db):
    """The attribution-rule world: a plan with its fee pair claimed
    (the claims join), a tagged expense with no signal, a tagged sale
    with no signal, and a node-pinned revenue entry. Returns the
    pieces the assertions address."""
    plan, fuel_job, expense, sale = await _seed_route_world(client, db)
    nodes = (
        (
            await db.execute(
                select(BuildPlanNode).where(BuildPlanNode.plan_id == plan.id)
            )
        )
        .scalars()
        .all()
    )
    fuel_node = next(node for node in nodes if node.type_id == FUEL)
    node_pinned = _row(next(_entry_seq), 1_000_000.0)
    db.add(node_pinned)
    await db.commit()
    await tag_entry(
        db, CORP, division=1, entry_id=expense.entry_id, plan_id=plan.id
    )
    await tag_entry(db, CORP, division=1, entry_id=sale.entry_id, plan_id=plan.id)
    await tag_entry(
        db,
        CORP,
        division=1,
        entry_id=node_pinned.entry_id,
        plan_id=plan.id,
        node_id=fuel_node.id,
    )
    await db.commit()
    return plan, fuel_node, expense, sale, node_pinned


@respx.mock
async def test_per_item_attribution_rule(client, chain_db):  # noqa: F811
    """The owner-settled rule end to end: the fee pair attributes
    through the claims join; the node-pinned revenue attributes to the
    node's type; the signal-less sale falls back to the plan's target;
    the signal-less expense rolls into the unattributed bucket — never
    a type's row. A matching transaction then OVERRIDES the sale's
    fallback: the market record wins (the strongest signal)."""
    await _login_director(client)
    _mock_director()
    plan, fuel_node, expense, sale, node_pinned = await _tagged_world(
        client, chain_db
    )

    view = await per_item_view(chain_db, CORP)

    assert view is not None
    rows = {row["type_id"]: row for row in view["rows"]}
    # The sale (+250M, no signal) falls back to the plan's target type.
    assert rows[TYPHOON]["revenue"] == 250_000_000.0
    assert rows[TYPHOON]["fees"] == 0.0
    assert rows[TYPHOON]["net"] == 250_000_000.0
    # The node-pinned revenue (+1M) attributes to the fuel node's type,
    # and the fee pair (110) rides the claims join onto the same type.
    assert rows[FUEL]["revenue"] == 1_000_000.0
    assert rows[FUEL]["fees"] == 110.0
    assert rows[FUEL]["net"] == 1_000_000.0 - 110.0
    # The expense with no signal: the unattributed bucket, never a row.
    assert view["unattributed"]["expenses"] == 50_000_000.0
    assert view["unattributed"]["entries"] == 1
    assert not any(row["expenses"] for row in view["rows"])
    # Both entries attribute against the one plan.
    assert rows[TYPHOON]["plans"] == 1 and rows[FUEL]["plans"] == 1
    # The earns-first order: the target's 250M heads the table.
    assert view["rows"][0]["type_id"] == TYPHOON

    # A matching transaction re-attributes the sale: the transactions
    # join overrides the target-type fallback (the strongest signal).
    chain_db.add(
        WalletTransaction(
            owner_type="corporation",
            owner_id=CORP,
            division=1,
            transaction_id=7_100,
            journal_ref_id=sale.entry_id,
            type_id=CARBIDE,
            is_buy=False,
            quantity=10,
            unit_price=25_000_000.0,
            client_id=None,
            date=sale.date,
        )
    )
    await chain_db.commit()

    view = await per_item_view(chain_db, CORP)
    rows = {row["type_id"]: row for row in view["rows"]}

    assert rows[CARBIDE]["revenue"] == 250_000_000.0
    assert rows[CARBIDE]["sold"] == 10
    assert TYPHOON not in rows  # the fallback no longer applies
    # The name reads through the SDE mirror (the world's real name).
    assert rows[CARBIDE]["name"] == "Tungsten Carbide"


@respx.mock
async def test_per_item_multi_line_entry_splits_by_value(client, chain_db):  # noqa: F811
    """A multi-item sale attributes proportionally to each line's
    value — never by count."""
    await _login_director(client)
    _mock_director()
    plan, fuel_node, expense, sale, node_pinned = await _tagged_world(
        client, chain_db
    )
    # The sale's transaction: two lines valued 25M and 75M — a 1:3
    # split of the 250M proceeds.
    chain_db.add_all(
        [
            WalletTransaction(
                owner_type="corporation",
                owner_id=CORP,
                division=1,
                transaction_id=7_101,
                journal_ref_id=sale.entry_id,
                type_id=CARBIDE,
                is_buy=False,
                quantity=1,
                unit_price=25_000_000.0,
                client_id=None,
                date=sale.date,
            ),
            WalletTransaction(
                owner_type="corporation",
                owner_id=CORP,
                division=1,
                transaction_id=7_102,
                journal_ref_id=sale.entry_id,
                type_id=FUEL,
                is_buy=False,
                quantity=2,
                unit_price=37_500_000.0,
                client_id=None,
                date=sale.date,
            ),
        ]
    )
    await chain_db.commit()

    view = await per_item_view(chain_db, CORP)
    rows = {row["type_id"]: row for row in view["rows"]}

    # The 250M sale splits 1:3 across the two lines' values.
    assert rows[CARBIDE]["revenue"] == 62_500_000.0
    assert rows[FUEL]["revenue"] == 1_000_000.0 + 187_500_000.0


@respx.mock
async def test_per_item_dismissed_never_counts(client, chain_db):  # noqa: F811
    """A dismissed entry is out of both the plan ledger and the
    per-item view — the settled lifecycle rule."""
    await _login_director(client)
    _mock_director()
    plan, fuel_node, expense, sale, node_pinned = await _tagged_world(
        client, chain_db
    )
    # Dismiss the sale: its 250M leaves the per-item view.
    await dismiss_entry(chain_db, CORP, division=1, entry_id=sale.entry_id)
    await chain_db.commit()

    view = await per_item_view(chain_db, CORP)

    rows = {row["type_id"]: row for row in view["rows"]}
    assert TYPHOON not in rows  # the dismissed sale never attributes


@respx.mock
async def test_markets_analytics_renders_per_item(client, chain_db):  # noqa: F811
    """The dashboard's per-item table: the earns-first rows, the
    attribution's honest numbers, and the unattributed-costs footer."""
    await _login_director(client)
    _mock_director()
    plan, fuel_node, expense, sale, node_pinned = await _tagged_world(
        client, chain_db
    )

    page = await client.get("/markets/analytics")

    assert page.status_code == 200
    assert "Item ledger — what earns, what burns" in page.text
    # The two-lens note (owner direction 2026-12-23): the type lens
    # never reads as campaign profit, and the pointer to the P&L lens.
    assert "Realized by campaign" in page.text
    assert "never a campaign's profit" in page.text
    # #owner 2026-12-17: the dense sections fold into closed-by-default
    # panels keyed for the per-browser memory, the summary count keeping
    # a closed panel informing.
    assert (
        '<details class="plan-section" data-section="analytics-per-item">'
        in page.text
    )
    assert "/static/plan-sections.js" in page.text
    assert "Typhoon" in page.text
    assert "Test Fuel Block" in page.text
    assert "Unattributed costs" in page.text
    assert "50.00 M Ƶ" in page.text


# --- #362's remainders: sortable rows, order tracking, relist suggestion ------


@respx.mock
async def test_markets_analytics_sortable_rows(client, chain_db):  # noqa: F811
    """The per-plan rows sort server-side (the jobs/journal pattern):
    whitelisted keys with natural first directions, the active column
    flipping itself, unknown keys dropping silently back to the
    newest-first default."""
    await _login_director(client)
    _mock_director()
    plan, fuel_job, expense, sale = await _seed_route_world(client, chain_db)
    await tag_entry(
        chain_db, CORP, division=1, entry_id=sale.entry_id, plan_id=plan.id
    )
    await chain_db.commit()

    # Default: no sort state, newest-first, headers link their natural
    # first directions.
    page = await client.get("/markets/analytics")
    assert page.status_code == 200
    assert "sort=net&amp;dir=desc" in page.text
    assert 'aria-sort' not in page.text

    # Net descending (the links always carry dir — the journal pattern):
    # the plan's net (250M − 110 fee) heads the table.
    page = await client.get("/markets/analytics?sort=net&dir=desc")
    assert page.status_code == 200
    assert 'aria-sort="descending"' in page.text

    # The active column flips itself on the second click.
    page = await client.get("/markets/analytics?sort=net&dir=asc")
    assert page.status_code == 200
    assert 'aria-sort="ascending"' in page.text
    assert "sort=net&amp;dir=desc" in page.text

    # An unknown column drops silently back to the default order.
    page = await client.get("/markets/analytics?sort=nope")
    assert page.status_code == 200
    assert 'aria-sort' not in page.text


@respx.mock
async def test_markets_analytics_current_orders(client, chain_db):  # noqa: F811
    """#362's order tracking: the corp's live orders render from #365's
    sync — sells first, the derived expiry, the honest absence when
    the sync holds nothing."""
    await _login_director(client)
    _mock_director()
    chain_db.add_all(
        [
            CorpMarketOrder(
                owner_type="corporation",
                owner_id=CORP,
                order_id=7_200,
                region_id=10000002,
                type_id=TYPHOON,
                location_id=6001,
                is_buy_order=False,
                price=73_900_000.0,
                volume_remain=24,
                volume_total=25,
                min_volume=1,
                escrow=None,
                range="station",
                issued=utc_now() - timedelta(days=2),
                duration=90,
                issued_by=1234,
                wallet_division=1,
            ),
            CorpMarketOrder(
                owner_type="corporation",
                owner_id=CORP,
                order_id=7_201,
                region_id=10000002,
                type_id=FUEL,
                location_id=6001,
                is_buy_order=True,
                price=18.1,
                volume_remain=1695,
                volume_total=1695,
                min_volume=1,
                escrow=30_690_903.0,
                range="station",
                issued=utc_now() - timedelta(days=1),
                duration=90,
                issued_by=1234,
                wallet_division=5,
            ),
        ]
    )
    await chain_db.commit()

    page = await client.get("/markets/analytics")

    assert page.status_code == 200
    assert "Current orders" in page.text
    assert (
        '<details class="plan-section" data-section="analytics-orders">'
        in page.text
    )
    assert "Typhoon" in page.text
    assert "Test Fuel Block" in page.text
    # Sells first, buys after.
    assert page.text.index(">Sell<") < page.text.index(">Buy<")
    assert "Div 5" in page.text
    # Expiry = issued + duration, derived: 90 days from two days back.
    assert "in 87 d" in page.text


@respx.mock
async def test_relist_suggestion_on_completed_plan(client, chain_db):  # noqa: F811
    """#362's sell-price suggestion: a plan past the build (sales, #387)
    carries the pricing facts at its pinned market in the presence
    block — the floor ask, the 30-day range, the realized average —
    fixed slots, the price staying the owner's."""
    from app.models import MarketHistory, MarketOrder

    await _login_director(client)
    _mock_director()
    plan, fuel_job, expense, sale = await _seed_route_world(client, chain_db)
    plan.status = "sales"
    # The campaign window: the plan exported three days back, so the
    # sale (two hours ago) falls inside it.
    plan.created_at = utc_now() - timedelta(days=3)
    now = utc_now()
    chain_db.add_all(
        [
            # The sale: +1,050,000 with its transaction dangling through
            # the fallback (division + timestamp + amount).
            WalletTransaction(
                owner_type="corporation",
                owner_id=CORP,
                division=1,
                transaction_id=7_300,
                journal_ref_id=None,
                type_id=TYPHOON,
                is_buy=False,
                quantity=10,
                unit_price=105_000.0,
                client_id=None,
                date=now - timedelta(hours=2),
            ),
            # The pinned market's book and candles (The Forge seeds
            # enabled — the resolved default).
            MarketOrder(
                order_id=7_301,
                region_id=10000002,
                type_id=TYPHOON,
                system_id=30000142,
                location_id=60003760,
                is_buy_order=False,
                price=75_000_000.0,
                volume_remain=5,
                volume_total=5,
                min_volume=1,
                range="region",
                issued=now - timedelta(days=1),
                duration=90,
            ),
            *[MarketHistory(
                region_id=10000002,
                type_id=TYPHOON,
                date=now.date() - timedelta(days=i),
                average=70_000_000.0 + i * 100_000.0,
                highest=80_000_000.0,
                lowest=60_000_000.0,
                order_count=50,
                volume=100,
            ) for i in range(30)],
        ]
    )
    sale.amount = 1_050_000.0
    sale.ref_type = "market_transaction"
    sale.date = now - timedelta(hours=2)
    await chain_db.commit()
    await tag_entry(
        chain_db, CORP, division=1, entry_id=sale.entry_id, plan_id=plan.id
    )
    await chain_db.commit()

    page = await client.get(f"/plans/{plan.id}", params={"tab": "market"})

    assert page.status_code == 200
    assert "Relist suggestion at" in page.text
    assert "The Forge" in page.text
    # The floor ask and the realized average render.
    assert "75,000,000.00 Ƶ" in page.text
    assert "105,000.00 Ƶ per unit" in page.text
    # The 30-day range renders beside them.
    assert "30-day range" in page.text


@respx.mock
async def test_markets_analytics_listing_column(client, chain_db):  # noqa: F811
    """#530 (the Traded where column's second half, owner direction
    2026-12-26): the campaign's listing read — the listed market(s)
    when the corporation's own sell orders are up, the ideal market
    (the highest floor ask across the enabled hubs) when nothing is
    listed. The where-history rides the row's hover."""
    from app.models import MarketOrder, UniverseLocation

    await _login_director(client)
    _mock_director()
    plan, _fuel_job, expense, sale = await _seed_route_world(client, chain_db)
    await tag_entry(
        chain_db, CORP, division=1, entry_id=expense.entry_id, plan_id=plan.id
    )
    await tag_entry(
        chain_db, CORP, division=1, entry_id=sale.entry_id, plan_id=plan.id
    )
    await chain_db.commit()
    chain_db.add(
        UniverseLocation(
            location_id=6100,
            name="Hek VIII — Moon 6",
            kind="station",
            system_id=None,
            region_id=None,
        )
    )
    await chain_db.commit()

    # The ideal case: nothing listed, a Forge ask for the target.
    chain_db.add(
        MarketOrder(
            order_id=940_001,
            region_id=10000002,
            type_id=plan.target_type_id,
            location_id=60005686,
            is_buy_order=False,
            price=70_000_000.0,
            volume_remain=400,
            volume_total=400,
            min_volume=1,
            range="region",
            issued=utc_now() - timedelta(days=1),
            duration=90,
        )
    )
    await chain_db.commit()
    page = (await client.get("/markets/analytics")).text
    assert "Ideal: The Forge" in page
    assert "ask 70.00 M" in page

    # The listed case: the corporation's own sell order — its market
    # names the column, the ideal read stands down.
    chain_db.add(
        CorpMarketOrder(
            owner_type="corporation",
            owner_id=CORP,
            order_id=940_002,
            region_id=10000030,
            type_id=plan.target_type_id,
            location_id=6100,
            is_buy_order=False,
            price=73_000_000.0,
            volume_remain=10,
            volume_total=10,
            min_volume=1,
            escrow=None,
            range="station",
            issued=utc_now() - timedelta(days=2),
            duration=90,
        )
    )
    await chain_db.commit()
    page = (await client.get("/markets/analytics")).text
    assert "Hek VIII — Moon 6" in page
    assert "10 left at 73.00 M" in page
    assert "Ideal:" not in page
