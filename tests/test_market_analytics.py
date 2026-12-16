"""The market analytics dashboard (M17's aggregation layer, owner
direction 2026-12-15): realized P&L cross-plan — the totals tiles,
the per-plan rows with drill-down into each plan's Market tab, and
the wallet flow chart migrated from /corp/wallets (the wallets page
keeps balances, journal, and reconciliation). The per-plan
granularity's own surface (the Market tab's realized tiles) rides
along: the dense ledger line gave way to the tile row. The per-item
view (#363) tests the attribution rule of record: transactions join →
node tag → target-type fallback, expenses never falling back."""

import respx
from sqlalchemy import select

from app.db import utc_now
from app.models import BuildPlanNode, WalletTransaction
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
    # Both flow charts render (owner direction 2026-12-15): the
    # plan-attributed P&L — the page's headline — and the wallet's
    # total-movement lens for comparison.
    assert page.text.count("data-wallet-chart") == 2
    assert "Plan P&L over time" in page.text
    assert "Wallet flow — every entry" in page.text
    # The per-plan row drills into the plan's Market tab.
    assert (
        f'href="/plans/{plan.id}?tab=market#realized-ledger"' in page.text
    )
    # The migrated flow chart renders (the seeded journal buckets).
    assert "data-wallet-chart" in page.text

    # The plan's own Market tab carries the realized tiles.
    detail = await client.get(f"/plans/{plan.id}", params={"tab": "market"})
    assert "Net realized" in detail.text
    assert "Returns tagged" in detail.text
    assert "Tagged expenses" in detail.text

    # The wallets page keeps the balances and journal, not the chart.
    wallets = await client.get("/corp/wallets")
    assert "data-wallet-chart" not in wallets.text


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


@respx.mock
async def test_markets_analytics_keeps_the_archived_record(
    client, chain_db  # noqa: F811
):
    """Archived plans stay on the dashboard — their rows are the
    historical record it exists to read; plans with nothing realized
    stay off."""
    await _login_director(client)
    _mock_director()
    plan, fuel_job, expense, sale = await _seed_route_world(client, chain_db)
    await tag_entry(
        chain_db, CORP, division=1, entry_id=expense.entry_id, plan_id=plan.id
    )
    plan.status = "archived"
    plan.archived_at = utc_now()
    await chain_db.commit()

    page = await client.get("/markets/analytics")

    assert page.status_code == 200
    assert plan.name in page.text
    assert ">Archived<" in page.text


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
async def test_markets_analytics_page_renders_the_flow_chart(
    client, db_session  # noqa: F811
):
    """The chart migrated from /corp/wallets (owner direction
    2026-12-15): the legend, the SVG with its hit lanes (aria labels
    carrying every series' value — the keyboard/screen-reader
    readout), and the same buckets the wallets page used to render —
    now under the Market nav's analytics dashboard. The wallets page
    keeps the balances and journal, not the chart."""
    await _login_with_main(client, db_session)
    await _seed_wallet_world(db_session)
    _mock_common()

    response = await client.get("/markets/analytics")

    assert response.status_code == 200
    assert "data-wallet-chart" in response.text
    assert ">Revenue</span>" in response.text
    # The fee day: 57.6M + 4.1M expenses, no revenue.
    assert "net -61.7M Ƶ" in response.text
    # The contract day: +250M revenue, -50M donation.
    assert "net +200.0M Ƶ" in response.text
    assert "/static/wallet-chart.js" in response.text

    # The wallets page keeps the balances and journal, not the chart.
    wallets = await client.get("/corp/wallets")
    assert "data-wallet-chart" not in wallets.text
    assert "/static/wallet-chart.js" not in wallets.text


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
    assert "Per-item realized" in page.text
    assert "Typhoon" in page.text
    assert "Test Fuel Block" in page.text
    assert "Unattributed costs" in page.text
    assert "50.00 M Ƶ" in page.text
