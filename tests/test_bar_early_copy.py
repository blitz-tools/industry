"""The copy-job early-start glyph: pinned at the _bar_view level.

The live run's question (2026-12-18): does the wave-3 invention copy
trigger the glyph when the BPO frees? The rule — a future copy job
glyphs its containing phase segment when no job on its lock domain
straddles now. Pinned in both directions: the lock busy (the prior
copy running) reads nothing; the lock free in the gap before the
wave opens whispers early start."""

from app.scheduler import InstallEntry, PhaseSpan, Wave, WaveSchedule
from app.wave_views import _bar_view

MAIN = 1234


def _copy_entry(type_id, install, hours, lock=644, wave=2):
    return InstallEntry(
        character_id=MAIN,
        type_id=type_id,
        phase=1,
        activity_id=5,
        runs=2,
        hours=hours,
        name="Copy — Widget",
        wave=0,  # the merge assigns; _bar_view reads install/end only
        install_hours=install,
        end_hours=install + hours,
        lock_type_id=lock,
    )


def _schedule(entries):
    return WaveSchedule(
        window_hours=4,
        phases=(
            PhaseSpan(
                phase=1,
                start_hours=0.0,
                end_hours=12.0,
                jobs=len(entries),
                waves=(1,),
                share=1.0,
            ),
        ),
        waves=(
            Wave(
                index=1,
                phase=1,
                install_hours=0.0,
                end_hours=2.0,
                jobs=(entries[0],),
            ),
            Wave(
                index=2,
                phase=1,
                install_hours=entries[1].install_hours,
                end_hours=entries[1].end_hours,
                jobs=(entries[1],),
            ),
        ),
        install_lists={MAIN: tuple(entries)},
        unscheduled=(),
        end_hours=12.0,
    )


def test_the_copy_glyphs_when_the_bpo_frees():
    """The prior copy ended at 2; the next sits at 4 (the window
    boundary). At now=3 the lock is free and the wave is future —
    the glyph fires with the job in the hover."""
    a = _copy_entry(644, 0.0, 2.0, wave=1)
    b = _copy_entry(644, 4.0, 2.0, wave=2)
    bar = _bar_view(_schedule((a, b)), 3.0, {})
    eligible = [seg for seg in bar["segments"] if seg.get("early_title")]
    assert len(eligible) == 1
    assert "Copy — Widget ×2" in eligible[0]["early_title"]
    assert "W2" in eligible[0]["early_title"]


def test_the_busy_bPO_reads_nothing():
    """The prior copy straddles now — the BPO is busy, no glyph."""
    a = _copy_entry(644, 0.0, 2.0, wave=1)
    b = _copy_entry(644, 4.0, 2.0, wave=2)
    bar = _bar_view(_schedule((a, b)), 1.0, {})
    assert not [
        seg for seg in bar["segments"] if seg.get("early_title")
    ]


def test_a_different_bpos_copy_does_not_block():
    """The straddling job is on ANOTHER original — the lock domain
    differs, the glyph fires (the BPO in question is free)."""
    a = _copy_entry(700, 0.0, 4.0, lock=700, wave=1)  # another BPO
    b = _copy_entry(644, 4.0, 2.0, wave=2)
    bar = _bar_view(_schedule((a, b)), 2.0, {})
    eligible = [seg for seg in bar["segments"] if seg.get("early_title")]
    assert len(eligible) == 1
    assert "W2" in eligible[0]["early_title"]
