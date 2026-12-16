"""The market analytics dashboard (M17's aggregation layer, owner
direction 2026-12-15): realized P&L cross-plan — the totals tiles,
the per-plan rows with drill-down into each plan's Market tab, and
the wallet flow chart migrated from /corp/wallets (the wallets page
keeps balances, journal, and reconciliation). The per-plan
granularity's own surface (the Market tab's realized tiles) rides
along: the dense ledger line gave way to the tile row."""

import respx

from app.db import utc_now
from app.wallet import (
    dismiss_entry,
    realized_pl_series,
    tag_entry,
)
from tests.test_corp_wallets import (  # noqa: F401
    _login_with_main,
    _mock_common,
    _seed_wallet_world,
)
from tests.test_planner_chain import chain_db  # noqa: F401  (fixture)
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
