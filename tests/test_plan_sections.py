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
async def test_plan_detail_section_defaults(client, chain_db):  # noqa: F811
    await _login(client)
    export = await client.post(
        "/plans", data={"target": 644, "qty": 10}, follow_redirects=False
    )
    plan_id = int(export.headers["location"].rsplit("/", 1)[1])

    response = await client.get(f"/plans/{plan_id}")

    assert response.status_code == 200
    text = response.text
    # The execution story (the owner's 2026-12-04 ordering call): the
    # chain and the waves open — what's being built, then what to
    # install — everything else closed (the acquisition table stepped
    # back to closed; its count line still informs). The same keys as
    # the calculated page — one remembered preference per section
    # covers both surfaces.
    assert _section_state(text, "Reverse chain") is True
    assert _section_state(text, "Wave installs") is True
    assert _section_state(text, "Raw materials — acquisition") is False
    assert _section_state(text, "Required blueprints") is False
    assert _section_state(text, "Participants") is False
    # The detail's Job allocation section is gone (the owner's
    # 2026-12-04 review call — the phase tree and the install cards
    # carry the who-builds-what).
    assert "Job allocation" not in text
    # The section ORDER is the story: chain, waves, acquisition, then
    # the draft-only support sections.
    assert text.index('data-section="Reverse chain"') < text.index(
        'data-section="Wave installs"'
    )
    assert text.index('data-section="Wave installs"') < text.index(
        'data-section="Raw materials — acquisition"'
    )
    assert text.index('data-section="Raw materials — acquisition"') < text.index(
        'data-section="Required blueprints"'
    )
    assert '>Collapse all</button>' in text
    assert "plan-sections.js" in text
