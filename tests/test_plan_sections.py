"""The plan screens' collapsible sections (the M9-era length
cleanup): every h2 section renders as a details whose summary carries
the heading, a chevron, and a one-line count — the chain and the
acquisition table default open, the rest closed — with open/closed
remembered per browser (plan-sections.js) and Expand-all / Collapse-all
chips in the phase panels. Content stays in the DOM either way, so
every existing content assertion is unaffected; these tests pin the
collapse structure and the defaults."""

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
    assert _section_state(text, "Time") is False
    assert _section_state(text, "Job allocation") is False
    assert _section_state(text, "Market — build vs buy") is False
    # Summaries carry the one-line counts so closed sections inform.
    assert "plan-section-count" in text
    assert re.search(r"\d+ phases · \d+ nodes", text)  # the chain count
    assert re.search(r"\d+ types", text)  # the acquisition count
    # The phase panel carries the single state-swapping bulk chip
    # ("Collapse all" — every phase row renders open; plan-sections.js
    # flips the label to "Expand all" once any row closes).
    assert '>Collapse all</button>' in text
    assert "Expand all" not in text
    # The remembering script rides the page.
    assert "plan-sections.js" in text


@respx.mock
async def test_plan_detail_section_defaults(client, chain_db):  # noqa: F811
    await _login(client)
    export = await client.post(
        "/plans", data={"target": 644, "qty": 10}, follow_redirects=False
    )
    plan_id = int(export.headers["location"].rsplit("/", 1)[1])

    response = await client.get(f"/plans/{plan_id}")

    assert response.status_code == 200
    text = response.text
    # The same keys as the calculated page — one remembered
    # preference per section covers both surfaces.
    assert _section_state(text, "Reverse chain") is True
    assert _section_state(text, "Raw materials — acquisition") is True
    assert _section_state(text, "Required blueprints") is False
    assert _section_state(text, "Time") is False
    assert _section_state(text, "Job allocation") is False
    assert '>Collapse all</button>' in text
    assert "plan-sections.js" in text
    # The detail's allocation section carries the shared remember key
    # (the id is the calculated page's fragment target, not needed here).
    assert 'data-section="Job allocation"' in text


@respx.mock
async def test_allocation_fragment_wraps_the_section(client, chain_db):  # noqa: F811
    """The fetch path's fragment returns the wrapped section — the
    details element with its remember key, so the swapped-in markup
    carries the collapse machinery with it."""
    await _login(client)
    page = await client.get("/planner/plan", params={"target": 644, "qty": 10})
    deal = re.search(r"deal=(20410\.\d+-5678)", page.text)
    assert deal
    response = await client.get(
        "/planner/allocation",
        params={"target": 644, "qty": 10, "deal": deal.group(1)},
        headers={"X-Requested-With": "fetch"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert '<details class="plan-section" id="job-allocation"' in payload["html"]
    assert 'data-section="Job allocation"' in payload["html"]
