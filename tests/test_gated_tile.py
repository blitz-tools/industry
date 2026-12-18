"""#333 slice 2: the wave gates the unbacked job — the per-tile BPC
backing, the invention-pending gating flavor, and the unbacked tile's
wait surface. The redeal pass's pool fact (bpc_pool_runs, maintained
per #333 slice 1) is the tile's supply verdict; the walk below (the
headless dev-deployment validation) exercises the full arc."""

from types import SimpleNamespace

from app.plans import gating_text
from app.wave_views import _tile_state


def _entry(runs=10, install=0.0, hours=1.0, activity_id=1, type_id=2185):
    return SimpleNamespace(
        type_id=type_id,
        phase=5,
        activity_id=activity_id,
        runs=runs,
        install_hours=install,
        end_hours=install + hours,
    )


def _node_view(state="ready", pool=10, gating=None):
    return {
        "state": state,
        "gating": gating,
        "bpc_pool_runs": pool,
        "deliver_in": None,
    }


# --- The per-tile backing ------------------------------------------------------------


def test_the_unbacked_job_never_reads_executable():
    """The live plan-3 finding: a settled pool of 10 against a 20-run
    node deals 2 jobs of 10 — the FIRST is backed (its cumulative 10
    ≤ the pool), the SECOND is the unbacked tail. The unbacked tile
    waits on the loop's supply; the backed tile installs."""
    node_view = _node_view(pool=10)
    first = _tile_state(_entry(runs=10), node_view, now_hours=0.0, backed=True)
    second = _tile_state(
        _entry(runs=10), node_view, now_hours=0.0, backed=False
    )
    assert first[1] == "Ready to install"
    assert second[1] == "waiting on BPC supply — pool holds 10 of the node's runs"
    assert second[0] == ""  # neutral class — never a ready/running look


def test_backing_none_never_gates():
    """A node without a pool fact (an original held, or a non-copy
    node) carries backing None — its own state machine owns the
    gating, the backing hook stays silent."""
    node_view = {"state": "ready", "gating": None, "deliver_in": None}
    state = _tile_state(_entry(), node_view, now_hours=0.0, backed=None)
    assert state[1] == "Ready to install"


def test_running_reality_beats_the_backing_verdict():
    """A job the correlation read as running (installed against a copy
    that arrived) reads running regardless of the backing walk —
    reality wins, the same rule as every tile state."""
    node_view = _node_view(state="running", pool=10)
    node_view["deliver_in"] = 3600
    state = _tile_state(
        _entry(), node_view, now_hours=0.0, backed=False
    )
    assert state[1] == "running"


# --- The invention-pending gating flavor ---------------------------------------------


def test_blueprint_missing_reads_pending_invention_for_overlay_nodes():
    """#333 slice 2: a blueprint-missing node the chain INVENTS reads
    the pending-invention story — the invention plan sizes the
    attempts — never the plain not-owned line. The calculated page's
    own phrasing, one vocabulary both sides."""
    node = SimpleNamespace(
        state_reason="blueprint-missing",
        blueprint_type_id=2186,
        bpc_pool_runs=None,
        bp_demand_runs=None,
        runs=20,
    )
    assert gating_text(node, set(), invention_types={2186}) == (
        "BPCs pending invention — the invention plan sizes the attempts"
    )
    # Without the overlay set: the plain line stands (the LP flavor
    # chain unchanged).
    assert gating_text(node, set()) == "blueprint not owned"


def test_runs_short_keeps_its_own_text():
    """The runs-short phrasing is unchanged — the per-tile backing is
    the tile's surface; the node's gating line keeps #219's form."""
    node = SimpleNamespace(
        state_reason="runs-short",
        blueprint_type_id=2186,
        bpc_pool_runs=10,
        bp_demand_runs=20,
        runs=20,
    )
    assert gating_text(node, set(), invention_types={2186}) == (
        "pool BPCs hold 10 of 20 runs"
    )
