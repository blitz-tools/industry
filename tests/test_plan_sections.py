"""The plan screens' collapsible sections and the detail page's tab
strip. The calculated page keeps the M9-era collapsible sections:
every h2 section renders as a details whose summary carries the
heading, a chevron, and a one-line count — the chain and the
acquisition table default open, the rest closed — with open/closed
remembered per browser (plan-sections.js) and Expand-all /
Collapse-all chips in the phase panels. The plan DETAIL renders the
same panels as tabs under the wave bar (the owner's 2026-12-05
layout call): the URL's `tab` picks the visible one, the first tab
is the loading default, and every panel stays in the DOM (hidden,
never absent — the collapsible-sections rule, so content assertions
are unaffected either way)."""

import re
from urllib.parse import parse_qs, urlparse

import respx

from tests.conftest import token_response
from tests.test_planner_chain import chain_db  # noqa: F401 (fixture)
from tests.test_planner_plan import planner_db  # noqa: F401 (fixture)

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"


async def _login(client):
    respx.post(SSO_TOKEN_URL).respond(json=token_response())
    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})


def _section_state(text: str, key: str) -> bool | None:
    """Whether one plan-section renders open (None when absent)."""
    match = re.search(
        r'<details class="plan-section"(?: id="[^"]*")? '
        r'data-section="' + re.escape(key) + r'"( open)?>',
        text,
    )
    if match is None:
        return None
    return match.group(1) is not None


def _panel_hidden(text: str, panel_id: str) -> bool | None:
    """Whether one detail tab panel renders hidden (None when absent).
    Every panel stays in the DOM; `hidden` is the only difference
    between the visible tab and the rest."""
    match = re.search(
        r'<section class="plan-tab-panel" id="'
        + re.escape(panel_id)
        + r'"( hidden)?>',
        text,
    )
    if match is None:
        return None
    return match.group(1) is not None


@respx.mock
async def test_calculated_page_section_defaults(client, chain_db):  # noqa: F811
    await _login(client)
    response = await client.get("/planner/plan", params={"target": 644, "qty": 10})
    assert response.status_code == 200
    text = response.text
    # The default-open sections: the chain and the acquisition table.
    assert _section_state(text, "Reverse chain") is True
    assert _section_state(text, "Raw materials — acquisition") is True
    # Everything else starts closed — the page de-busies on arrival.
    assert _section_state(text, "Required blueprints") is False
    assert _section_state(text, "Participants") is False
    assert _section_state(text, "Market — build vs buy") is False
    # The deal folded into the chain's node rows and the install cards
    # left for the rendered plan: neither section exists here.
    assert "Job allocation" not in text
    assert 'id="wave-installs"' not in text
    # Summaries carry the one-line counts so closed sections inform.
    assert "plan-section-count" in text
    assert re.search(r"\d+ phases · \d+ nodes", text)  # the chain count
    assert re.search(r"\d+ types", text)  # the acquisition count
    # The phase panel carries the single state-swapping bulk chip
    # ("Collapse all" — every phase row renders open; plan-sections.js
    # flips the label to "Expand all" once any row closes).
    assert '>Collapse all</button>' in text
    # The tuning story (the owner's 2026-12-04 fold): the chain with
    # the deal in its rows, then the participants read, then the
    # pre-commit reads.
    order = [
        "Reverse chain",
        "Participants",
        "Raw materials — acquisition",
        "Required blueprints",
        "Market — build vs buy",
    ]
    positions = [text.index(f'data-section="{key}"') for key in order]
    assert positions == sorted(positions)
    assert "Expand all" not in text
    # The remembering script rides the page.
    assert "plan-sections.js" in text


@respx.mock
async def test_plan_detail_tab_defaults(client, chain_db):  # noqa: F811
    await _login(client)
    export = await client.post(
        "/plans", data={"target": 644, "qty": 10}, follow_redirects=False
    )
    plan_id = int(export.headers["location"].rsplit("/", 1)[1])

    response = await client.get(f"/plans/{plan_id}")

    assert response.status_code == 200
    text = response.text
    # The tab strip replaces the collapsible sections from Reverse
    # chain down; the loading default is the FIRST tab — the chain,
    # the page's content — with every panel in the DOM (hidden, never
    # absent). The tab ORDER is the execution story: chain, waves,
    # acquisition, then the draft-only support tabs.
    assert 'class="plan-tabs"' in text
    labels = re.findall(
        r'class="plan-tab(?: selected)?" href="[^"]*"[^>]*>([\w ]+)</a>', text
    )
    assert labels[:2] == ["Reverse chain", "Wave installs"]
    assert "Raw materials" in labels
    assert "Required blueprints" in labels
    assert "Participants" in labels
    # First tab selected, its panel visible, every other panel hidden.
    selected = f'class="plan-tab selected" href="/plans/{plan_id}"'
    assert selected in text
    assert _panel_hidden(text, "plan-tab-chain") is False
    assert _panel_hidden(text, "wave-installs") is True
    assert _panel_hidden(text, "plan-tab-materials") is True
    assert _panel_hidden(text, "plan-tab-blueprints") is True
    assert _panel_hidden(text, "plan-tab-participants") is True
    # The tabs are bare names — never count-bearing summaries (the
    # owner's 2026-12-05 call; the counts live in the panels).
    assert "plan-tab-count" not in text
    # The first tab's href serializes to nothing (absence-means-
    # default keeps links honest); the others carry the tab param.
    assert f'href="/plans/{plan_id}?tab=materials"' in text
    assert f'href="/plans/{plan_id}?tab=blueprints"' in text
    assert f'href="/plans/{plan_id}?tab=participants"' in text
    # The detail's Job allocation section is gone (the owner's
    # 2026-12-04 review call — the phase tree and the install cards
    # carry the who-builds-what).
    assert "Job allocation" not in text
    # No collapsible sections remain on the detail (the calculated
    # page keeps them); the phase tree's bulk chip still works inside
    # the tab panel.
    assert 'class="plan-section"' not in text
    assert '>Collapse all</button>' in text
    assert "plan-sections.js" in text


@respx.mock
async def test_plan_detail_tab_param_selects_the_panel(client, chain_db):  # noqa: F811
    """The URL's `tab` picks the visible panel: an explicit tab
    renders selected with its panel visible and the chain hidden; an
    unknown key falls back to the first tab — a stale link
    re-resolves, never errors."""
    await _login(client)
    export = await client.post(
        "/plans", data={"target": 644, "qty": 10}, follow_redirects=False
    )
    plan_id = int(export.headers["location"].rsplit("/", 1)[1])

    market = await client.get(f"/plans/{plan_id}", params={"tab": "market"})
    assert market.status_code == 200
    assert _panel_hidden(market.text, "plan-tab-market") is False
    assert _panel_hidden(market.text, "plan-tab-chain") is True
    # The selected tab's own link keeps the param (the other tabs
    # re-serialize it too — the viewed state rides every link).
    assert f'href="/plans/{plan_id}?tab=market"' in market.text

    unknown = await client.get(f"/plans/{plan_id}", params={"tab": "nonsense"})
    assert unknown.status_code == 200
    assert _panel_hidden(unknown.text, "plan-tab-chain") is False
    assert _panel_hidden(unknown.text, "plan-tab-materials") is True


@respx.mock
async def test_sourcing_action_lands_on_the_acted_from_tab(
    client, chain_db  # noqa: F811
):  # noqa: F811
    """The land-where-you-acted rule's tab half: a marking form
    carrying the tab rides it through the 303 and the fetch path's
    final URL (a chip flipped on the Market tab never yanks the
    viewer to the chain); a form without the field (a stale page)
    lands on the first tab, never errors."""
    from sqlalchemy import select

    from app.models import BuildPlanNode

    await _login(client)
    export = await client.post(
        "/plans", data={"target": 644, "qty": 10}, follow_redirects=False
    )
    plan_id = int(export.headers["location"].rsplit("/", 1)[1])
    node = (
        await chain_db.execute(
            select(BuildPlanNode).where(
                BuildPlanNode.plan_id == plan_id, BuildPlanNode.type_id == 20410
            )
        )
    ).scalar_one()

    # The fetch path: the direct render shows the acted-from tab, and
    # the final URL names it (the history entry) — with #314's
    # consequence counts riding beside the tab when the flip changed
    # the necessity set.
    response = await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": node.id, "sourcing": "purchase", "tab": "market"},
        headers={"X-Requested-With": "fetch"},
        follow_redirects=False,
    )
    assert response.status_code == 200
    assert (
        response.headers["X-Final-Url"]
        == f"/plans/{plan_id}?tab=market&killed=2"
    )
    assert "makes 2 nodes unnecessary" in response.text
    assert _panel_hidden(response.text, "plan-tab-market") is False
    assert _panel_hidden(response.text, "plan-tab-chain") is True

    # The no-script path: the 303 carries the tab back, and the
    # revival counts ride it (the un-mark brings the nodes back).
    native = await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": node.id, "sourcing": "build", "tab": "market"},
        follow_redirects=False,
    )
    assert native.status_code == 303
    assert native.headers["location"] == (
        f"/plans/{plan_id}?tab=market&revived=2#phase-row-{node.phase}"
    )

    # A stale form (no tab field) lands on the first tab — the chain
    # serializes to nothing (absence-means-default); the consequence
    # counts still ride.
    stale = await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": node.id, "sourcing": "purchase"},
        follow_redirects=False,
    )
    assert stale.status_code == 303
    assert stale.headers["location"] == (
        f"/plans/{plan_id}?killed=2#phase-row-{node.phase}"
    )
